"""Secure lifecycle management for Taiga access and refresh tokens.

This module centralizes everything related to token authentication:

- loading tokens from the environment or from a versioned JSON file,
- renewing the access token through ``POST /api/v1/auth/refresh``,
- persisting rotated tokens atomically with restrictive permissions,
- serializing concurrent renewals with a process-wide lock,
- classifying authentication, authorization and connectivity errors.

Token values are never logged, included in exception messages or exposed in
``repr()`` output.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.parse import urlsplit, urlunsplit

import httpx

logger = logging.getLogger(__name__)

TOKEN_FILE_VERSION = 1
MAX_CONSECUTIVE_REFRESH_FAILURES = 3

# HTTP statuses meaning the refresh token itself is no longer usable.
_PERMANENT_REFRESH_STATUSES = frozenset({400, 401, 403})


class TokenError(Exception):
    """Base class for token-related errors (never contains token values)."""


class TokenConfigurationError(TokenError):
    """Raised when the token configuration is incomplete or invalid."""


class TokenStoreError(TokenError):
    """Raised when the token persistence file cannot be read or written safely."""


class TokenRefreshError(TokenError):
    """Raised when the access token cannot be renewed.

    Attributes:
        permanent: True when retrying cannot help (refresh token expired,
            revoked or rejected) and an interactive re-authentication is needed.
        status_code: Optional HTTP status code returned by the Taiga API.
    """

    def __init__(
        self,
        message: str,
        *,
        permanent: bool = False,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.status_code = status_code


def normalize_api_url(url: str) -> str:
    """Normalize a Taiga API URL so two spellings of the same instance compare equal.

    Scheme and host are case-insensitive and a trailing ``/api/v1`` (with or
    without slash) is ignored, since it is an API path, not part of the instance
    identity.
    """
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    if path.lower().endswith("/api/v1"):
        path = path[: -len("/api/v1")].rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))


def api_v1_base(api_url: str) -> str:
    """Return the ``/api/v1/`` base URL, accepting a URL that already ends with it."""
    base = api_url.strip().rstrip("/")
    if base.endswith("/api/v1"):
        return base + "/"
    return base + "/api/v1/"


def decode_jwt_exp(token: str) -> Optional[datetime]:
    """Best-effort extraction of the ``exp`` claim from a JWT.

    The signature is NOT verified. This is only used to schedule a refresh,
    never to accept or reject a token, so an unverified claim is acceptable.
    Returns None when the token is not a decodable JWT with a numeric ``exp``.
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1]
        padding = "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload + padding))
        exp = claims.get("exp") if isinstance(claims, dict) else None
        if isinstance(exp, bool) or not isinstance(exp, (int, float)):
            return None
        return datetime.fromtimestamp(float(exp), tz=timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        # ValueError covers JSONDecodeError and invalid base64; OverflowError
        # and OSError cover an out-of-range ``exp`` value.
        return None


def _parse_expires_at(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TokenStoreError("Token file contains an invalid 'expires_at' value.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise TokenStoreError("Token file contains an invalid 'expires_at' value.") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


@dataclass
class TokenState:
    """Tokens and metadata known about the current Taiga session."""

    access_token: str = field(repr=False)
    refresh_token: Optional[str] = field(default=None, repr=False)
    expires_at: Optional[datetime] = None
    api_url: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Serialize to the versioned on-disk format."""
        data: Dict[str, Any] = {
            "version": TOKEN_FILE_VERSION,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
        }
        if self.api_url:
            data["api_url"] = self.api_url
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TokenState":
        """Deserialize from the on-disk format, raising TokenStoreError if invalid."""
        version = data.get("version")
        if version != TOKEN_FILE_VERSION:
            raise TokenStoreError(
                f"Unsupported token file version {version!r}; expected {TOKEN_FILE_VERSION}."
            )
        access_token = data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            raise TokenStoreError("Token file does not contain a valid access token.")
        refresh_token = data.get("refresh_token")
        if refresh_token is not None and not isinstance(refresh_token, str):
            raise TokenStoreError("Token file contains an invalid refresh token.")
        api_url = data.get("api_url")
        if api_url is not None and not isinstance(api_url, str):
            raise TokenStoreError("Token file contains an invalid 'api_url' value.")
        return cls(
            access_token=access_token,
            refresh_token=refresh_token or None,
            expires_at=_parse_expires_at(data.get("expires_at")),
            api_url=api_url,
        )


class TokenFileStore:
    """Versioned JSON persistence for tokens, with atomic writes and 0600 permissions."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def load(self) -> Optional[TokenState]:
        """Load the token file, or return None when it does not exist."""
        if not self.path.exists():
            return None
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
        except OSError as exc:
            raise TokenStoreError(
                f"Cannot read token file '{self.path}': {exc.strerror or 'I/O error'}."
            ) from None
        except json.JSONDecodeError:
            raise TokenStoreError(f"Token file '{self.path}' is not valid JSON.") from None
        if not isinstance(data, dict):
            raise TokenStoreError(f"Token file '{self.path}' does not contain a JSON object.")

        self._warn_if_permissive()
        return TokenState.from_dict(data)

    def save(self, state: TokenState) -> None:
        """Persist the state atomically (same-directory temp file + os.replace)."""
        directory = self.path.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=".taiga-tokens-", suffix=".tmp", dir=str(directory)
            )
        except OSError as exc:
            raise TokenStoreError(
                f"Cannot prepare token file '{self.path}': {exc.strerror or 'I/O error'}."
            ) from None

        temp_path = Path(temp_name)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state.to_dict(), handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            self._fsync_directory(directory)
        except OSError as exc:
            raise TokenStoreError(
                f"Cannot write token file '{self.path}': {exc.strerror or 'I/O error'}."
            ) from None
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    def _warn_if_permissive(self) -> None:
        try:
            mode = self.path.stat().st_mode & 0o777
        except OSError:
            return
        if mode & 0o077:
            logger.warning(
                "Token file '%s' has mode %o; it should be restricted to 0600.",
                self.path,
                mode,
            )

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        try:
            dir_fd = os.open(str(directory), os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)


class TokenManager:
    """Owns the Taiga tokens, renews them and persists the result.

    Thread-safety: all state transitions happen under a re-entrant lock, so
    concurrent MCP tool calls trigger at most one refresh. A single process is
    expected to own a given token file.
    """

    def __init__(
        self,
        api_url: str,
        access_token: Optional[str] = None,
        refresh_token: Optional[str] = None,
        token_file: Optional[Path] = None,
        auto_refresh: bool = True,
        refresh_margin: int = 60,
        request_timeout: float = 30.0,
        http_post: Optional[Callable[..., Any]] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        if not api_url or not api_url.strip():
            raise TokenConfigurationError(
                "A Taiga API URL is required for token authentication (TAIGA_API_URL)."
            )
        self.api_url = api_url
        self._auto_refresh = auto_refresh
        self._refresh_margin = max(0, int(refresh_margin))
        self._request_timeout = request_timeout
        self._http_post = http_post or httpx.post
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._state: Optional[TokenState] = None
        self._store = TokenFileStore(token_file) if token_file else None
        self._persistence_enabled = self._store is not None
        self._on_token_updated: Optional[Callable[[str, Optional[str]], None]] = None
        self._consecutive_failures = 0
        self._refresh_disabled_reason: Optional[str] = None
        self._env_access_token = access_token
        self._env_refresh_token = refresh_token

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def initialize(self) -> None:
        """Load the initial tokens and make sure an access token is available."""
        with self._lock:
            self._load_initial_state_locked()
            state = self._require_state()
            if not state.access_token:
                if not state.refresh_token:
                    raise TokenConfigurationError(
                        "No Taiga access token available. Set TAIGA_TOKEN or "
                        "re-authenticate interactively."
                    )
                logger.info("Only a refresh token is configured; requesting an access token.")
                self._refresh_locked()
            elif self._auto_refresh and self._should_refresh_locked():
                try:
                    self._refresh_locked()
                except TokenRefreshError as exc:
                    if self._is_expired_locked():
                        raise
                    logger.warning(
                        "Proactive Taiga token refresh failed (%s); "
                        "keeping the current access token.",
                        exc,
                    )
            self._notify_update_locked()

    def ensure_valid_token(self) -> str:
        """Return a usable access token, refreshing it when it is about to expire."""
        with self._lock:
            state = self._require_state()
            if not state.access_token:
                return self._refresh_locked()
            if self._auto_refresh and self._should_refresh_locked():
                try:
                    return self._refresh_locked()
                except TokenRefreshError as exc:
                    if self._is_expired_locked():
                        raise
                    logger.warning(
                        "Taiga token refresh failed (%s); continuing with the current token.",
                        exc,
                    )
            return state.access_token

    def handle_unauthorized(self, stale_access_token: Optional[str]) -> Optional[str]:
        """React to an HTTP 401 by renewing the token once.

        Returns a fresh access token when the request can be replayed safely
        (a 401 means Taiga rejected the request before executing it), or None
        when no renewal is possible.
        """
        with self._lock:
            state = self._state
            if state is None or not state.access_token:
                return None
            if stale_access_token and state.access_token != stale_access_token:
                # Another concurrent call already renewed the token.
                return state.access_token
            if not self._auto_refresh or not state.refresh_token:
                return None
            try:
                return self._refresh_locked()
            except TokenRefreshError as exc:
                logger.error("Taiga authentication could not be renewed: %s", exc)
                return None

    def refresh(self) -> str:
        """Force a token refresh (raises TokenRefreshError on failure)."""
        with self._lock:
            return self._refresh_locked()

    def set_token_update_callback(
        self, callback: Optional[Callable[[str, Optional[str]], None]]
    ) -> None:
        """Register a callback invoked with the new (access, refresh) tokens."""
        with self._lock:
            self._on_token_updated = callback

    # ------------------------------------------------------------------
    # Introspection (no secret values)
    # ------------------------------------------------------------------

    @property
    def expires_at(self) -> Optional[datetime]:
        """Known access-token expiration, when derivable."""
        with self._lock:
            return self._state.expires_at if self._state else None

    @property
    def has_refresh_token(self) -> bool:
        with self._lock:
            return bool(self._state and self._state.refresh_token)

    @property
    def persistence_enabled(self) -> bool:
        return self._persistence_enabled

    # ------------------------------------------------------------------
    # Internal helpers (call with the lock held)
    # ------------------------------------------------------------------

    def _load_initial_state_locked(self) -> None:
        file_state: Optional[TokenState] = None
        if self._store is not None:
            try:
                file_state = self._store.load()
            except TokenStoreError as exc:
                logger.warning("Ignoring token file: %s", exc)
                logger.warning(
                    "Token persistence is disabled for this run. "
                    "Fix or remove the file to re-enable it."
                )
                self._persistence_enabled = False

            if file_state is not None:
                if file_state.api_url and normalize_api_url(
                    file_state.api_url
                ) != normalize_api_url(self.api_url):
                    logger.warning(
                        "Token file belongs to a different Taiga instance (%s); ignoring it.",
                        file_state.api_url,
                    )
                    self._persistence_enabled = False
                    file_state = None
                else:
                    logger.info("Loaded persisted Taiga tokens from '%s'.", self._store.path)
                    self._state = file_state

        # Precedence: a valid token file wins over environment variables because
        # it contains the most recent (possibly rotated) tokens. Environment
        # variables are the bootstrap values.
        if self._state is None and (self._env_access_token or self._env_refresh_token):
            self._state = TokenState(
                access_token=self._env_access_token or "",
                refresh_token=self._env_refresh_token,
                expires_at=(
                    decode_jwt_exp(self._env_access_token) if self._env_access_token else None
                ),
                api_url=self.api_url,
            )

        if self._state is None:
            raise TokenConfigurationError(
                "No Taiga token available. Set TAIGA_TOKEN/TAIGA_REFRESH_TOKEN "
                "or provide a valid TAIGA_TOKEN_FILE."
            )

    def _refresh_locked(self) -> str:
        state = self._require_state()
        if self._refresh_disabled_reason:
            raise TokenRefreshError(self._refresh_disabled_reason, permanent=True)
        if not state.refresh_token:
            raise TokenRefreshError(
                "No refresh token available. Set TAIGA_REFRESH_TOKEN or "
                "re-authenticate interactively.",
                permanent=True,
            )

        url = api_v1_base(self.api_url) + "auth/refresh"
        try:
            response = self._http_post(
                url,
                json={"refresh": state.refresh_token},
                timeout=self._request_timeout,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            permanent = status in _PERMANENT_REFRESH_STATUSES
            if permanent:
                self._disable_refresh(
                    "The Taiga refresh token is expired or revoked; "
                    "a new interactive authentication is required."
                )
            else:
                self._register_transient_failure()
            message = f"Taiga token refresh failed (HTTP {status})."
            if permanent:
                message += " Re-authenticate interactively."
            raise TokenRefreshError(message, permanent=permanent, status_code=status) from None
        except httpx.TimeoutException:
            self._register_transient_failure()
            raise TokenRefreshError(
                "Taiga token refresh timed out. Check network connectivity."
            ) from None
        except httpx.HTTPError as exc:
            self._register_transient_failure()
            raise TokenRefreshError(
                f"Taiga token refresh failed: cannot reach the Taiga API ({type(exc).__name__})."
            ) from None

        try:
            payload = response.json()
        except ValueError:
            raise TokenRefreshError("Taiga token refresh returned an invalid response.") from None
        if not isinstance(payload, dict):
            raise TokenRefreshError("Taiga token refresh returned an invalid response.")

        new_access = payload.get("auth_token")
        if not isinstance(new_access, str) or not new_access:
            raise TokenRefreshError("Taiga token refresh response did not contain an access token.")
        new_refresh = payload.get("refresh")
        if not isinstance(new_refresh, str) or not new_refresh:
            # Rotation is optional: keep the previous refresh token.
            new_refresh = state.refresh_token

        state.access_token = new_access
        state.refresh_token = new_refresh
        state.expires_at = decode_jwt_exp(new_access)
        state.api_url = self.api_url
        self._consecutive_failures = 0
        logger.info("Taiga access token refreshed successfully.")

        if self._persistence_enabled and self._store is not None:
            try:
                self._store.save(state)
            except TokenStoreError as exc:
                logger.error("Could not persist refreshed Taiga tokens: %s", exc)

        self._notify_update_locked()
        return state.access_token

    def _register_transient_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= MAX_CONSECUTIVE_REFRESH_FAILURES:
            self._disable_refresh(
                "Too many consecutive Taiga token refresh failures; automatic "
                "refresh is disabled until the server restarts."
            )

    def _disable_refresh(self, reason: str) -> None:
        if self._refresh_disabled_reason is None:
            self._refresh_disabled_reason = reason
            logger.error("%s", reason)

    def _notify_update_locked(self) -> None:
        state = self._state
        if state is None or self._on_token_updated is None:
            return
        try:
            self._on_token_updated(state.access_token, state.refresh_token)
        except Exception as exc:  # never log the exception message: it may hold a token
            logger.error("Token update callback failed (%s).", type(exc).__name__)

    def _require_state(self) -> TokenState:
        if self._state is None:
            raise TokenConfigurationError(
                "Token manager is not initialized; call initialize() first."
            )
        return self._state

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)

    def _is_expired_locked(self) -> bool:
        state = self._state
        return bool(state and state.expires_at and self._now() >= state.expires_at)

    def _should_refresh_locked(self) -> bool:
        state = self._state
        if state is None or state.expires_at is None:
            # Opaque token: expiration is unknown, renewal happens on HTTP 401.
            return False
        remaining = (state.expires_at - self._now()).total_seconds()
        return remaining <= self._refresh_margin
