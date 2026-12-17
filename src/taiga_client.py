# taiga_client.py
import logging
from typing import Any, Dict, List, Optional

import httpx
import requests
from pytaigaclient import TaigaClient
from pytaigaclient.exceptions import TaigaException

from src.config import settings
from src.token_manager import TokenManager

logger = logging.getLogger(__name__)

_SUPPORTED_AUTH_TYPES = ("normal", "ldap")

# Resources that use the `project=X` keyword argument pattern
_PROJECT_KWARG_RESOURCES = {"user_stories", "milestones"}

# Resources that require raw API calls due to pytaigaclient bugs
_RAW_API_RESOURCES = {"tasks"}

# All other resources use query_params={"project": X} pattern


def _normalize_host(host: str) -> str:
    """Return the Taiga instance root URL.

    pytaigaclient appends ``/api/v1/`` itself, so a configured URL that already
    ends with ``/api/v1`` (as shown in some Taiga examples) is trimmed here to
    avoid requesting ``/api/v1/api/v1/...``.
    """
    normalized = host.strip()
    if normalized.rstrip("/").lower().endswith("/api/v1"):
        normalized = normalized.rstrip("/")[: -len("/api/v1")]
    return normalized


class _TokenRefreshSession(requests.Session):
    """requests session that renews the token and replays a request once on HTTP 401.

    A 401 response means Taiga rejected the request before executing it, so
    replaying it once is safe even for write operations. No retry happens for
    403, timeouts or 5xx responses, where the outcome is unknown.
    """

    _RETRY_ATTRIBUTE = "_taiga_token_retried"
    _RETRY_EXCLUDED_PATHS = ("/auth/",)

    def __init__(self, token_manager: TokenManager) -> None:
        super().__init__()
        self._token_manager = token_manager

    def send(self, request, **kwargs):
        response = super().send(request, **kwargs)
        if response.status_code != 401:
            return response
        if getattr(request, self._RETRY_ATTRIBUTE, False):
            return response
        if any(path in request.path_url for path in self._RETRY_EXCLUDED_PATHS):
            return response

        stale_token = self._extract_token(request)
        fresh_token = self._token_manager.handle_unauthorized(stale_token)
        if not fresh_token:
            return response

        retried = request.copy()
        setattr(retried, self._RETRY_ATTRIBUTE, True)
        retried.headers["Authorization"] = f"Bearer {fresh_token}"
        response.close()
        logger.info("Replaying request once with a renewed Taiga access token.")
        return super().send(retried, **kwargs)

    @staticmethod
    def _extract_token(request) -> Optional[str]:
        header = request.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        return token if scheme.lower() in ("bearer", "application") and token else None


class TaigaClientWrapper:
    """
    A wrapper around the pytaiga-client library to manage API instance
    and authentication state.
    """

    def __init__(self, host: str):
        if not host:
            raise ValueError("Taiga host URL cannot be empty.")
        # Store host, but initialize client later during login/token auth
        self.host = _normalize_host(host)
        # Use the new client type
        self.api: Optional[TaigaClient] = None
        self.token_manager: Optional[TokenManager] = None
        logger.info(f"TaigaClientWrapper initialized for host: {self.host}")

    def login(self, username: str, password: str, auth_type: Optional[str] = None) -> bool:
        """
        Authenticates with the Taiga instance using username and password.

        Args:
            username: Taiga username.
            password: Taiga password.
            auth_type: "normal" (local accounts) or "ldap". Defaults to the
                TAIGA_AUTH_TYPE setting. "token" is treated as "normal" here:
                this method is the username/password path.
        """
        auth_type = (auth_type or settings.auth_type).lower()
        if auth_type == "token":
            auth_type = "normal"
        if auth_type not in _SUPPORTED_AUTH_TYPES:
            raise ValueError(
                f"Unsupported auth type '{auth_type}'. Expected one of: "
                f"{', '.join(_SUPPORTED_AUTH_TYPES)}."
            )
        try:
            # SECURITY: Don't log username to avoid credential exposure
            logger.info(f"Attempting login on {self.host} (type={auth_type})")
            if auth_type == "normal":
                api_instance = TaigaClient(host=self.host)
                api_instance.auth.login(username=username, password=password)
            else:
                # pytaigaclient's auth.login() only supports type "normal",
                # so request the token directly and hand it to the client.
                token = self._request_auth_token(auth_type, username, password)
                api_instance = TaigaClient(host=self.host, auth_token=token)
            self.api = api_instance
            logger.info("Login successful. Auth token acquired.")
            return True
        except TaigaException as e:
            # SECURITY: Don't log username in error messages
            logger.error(f"Taiga login failed: {e}", exc_info=False)
            self.api = None
            raise e
        except Exception as e:
            # SECURITY: Don't log username in error messages
            logger.error(f"An unexpected error occurred during login: {e}", exc_info=True)
            self.api = None
            # Wrap unexpected errors in TaigaException if needed, or re-raise
            raise TaigaException(f"Unexpected login error: {e}")

    def login_with_token(self, token_manager: TokenManager) -> bool:
        """Authenticates using a pre-issued Taiga access token.

        The token manager owns renewal and persistence; the client is updated
        whenever a fresh token is obtained.
        """
        access_token = token_manager.ensure_valid_token()
        session = _TokenRefreshSession(token_manager)
        api_instance = TaigaClient(host=self.host, auth_token=access_token, session=session)

        def _update_client(access: str, _refresh: Optional[str]) -> None:
            api_instance.update_token(access, token_type="Bearer")

        token_manager.set_token_update_callback(_update_client)
        self.token_manager = token_manager
        self.api = api_instance
        logger.info("Login successful using a Taiga access token.")
        return True

    def _request_auth_token(self, auth_type: str, username: str, password: str) -> str:
        """POST /api/v1/auth with the given auth type and return the auth token."""
        try:
            resp = httpx.post(
                f"{self.host.rstrip('/')}/api/v1/auth",
                json={"type": auth_type, "username": username, "password": password},
                timeout=30,
            )
            resp.raise_for_status()
            return resp.json()["auth_token"]
        except httpx.HTTPStatusError as e:
            # SECURITY: don't include request/response bodies (may echo credentials)
            raise TaigaException(
                f"{auth_type} login failed (HTTP {e.response.status_code})"
            ) from None
        except (httpx.HTTPError, KeyError, ValueError) as e:
            raise TaigaException(f"{auth_type} login failed: {type(e).__name__}") from None

    @property
    def is_authenticated(self) -> bool:
        """Checks if the client is currently authenticated (has an API instance with a token)."""
        # Check if api exists and has a token
        return self.api is not None and self.api.auth_token is not None

    def _ensure_authenticated(self):
        """Internal helper to check authentication before API calls."""
        if self.token_manager is not None:
            # Renew proactively when the token expiration is known.
            self.token_manager.ensure_valid_token()
        if not self.is_authenticated:
            logger.error("Action required authentication, but client is not logged in.")
            raise PermissionError("Client not authenticated. Please login first.")

    def list_resources(
        self, resource_type: str, project_id: Optional[int] = None, **filters
    ) -> List[Dict[str, Any]]:
        """
        Unified interface for listing resources, hiding pytaigaclient inconsistencies.

        Args:
            resource_type: The type of resource (e.g., 'user_stories', 'tasks', 'issues')
            project_id: The project ID to filter by (required for most resources)
            **filters: Additional filters to apply

        Returns:
            List of resource dictionaries

        Note:
            pytaigaclient has inconsistent APIs:
            - user_stories, milestones use: list(project=X, **filters)
            - tasks use raw API due to bug: api.get("/tasks", params={...})
            - issues, epics, etc use: list(query_params={...})
        """
        self._ensure_authenticated()

        if resource_type in _RAW_API_RESOURCES:
            # Workaround: pytaigaclient Tasks.list passes query_params but
            # TaigaClient.get expects params - use raw API call
            # See: https://github.com/talhaorak/pyTaigaClient/issues/XXX
            params = {"project": project_id, **filters} if project_id else filters
            endpoint = f"/{resource_type}"
            return self.api.get(endpoint, params=params)

        resource = getattr(self.api, resource_type, None)
        if resource is None:
            raise ValueError(f"Unknown resource type: {resource_type}")

        if resource_type in _PROJECT_KWARG_RESOURCES:
            # These resources accept project as a keyword argument
            if project_id:
                return resource.list(project=project_id, **filters)
            else:
                return resource.list(**filters)
        else:
            # Default pattern: use query_params dict
            query = {"project": project_id, **filters} if project_id else filters
            return resource.list(query_params=query)
