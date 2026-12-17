"""Tests for server startup in token authentication mode."""

from unittest.mock import MagicMock, patch

import pytest

import src.server
from src.token_manager import TokenRefreshError


@pytest.fixture(autouse=True)
def clean_sessions():
    src.server.active_sessions.clear()
    yield
    src.server.active_sessions.clear()


def token_settings() -> MagicMock:
    settings = MagicMock()
    settings.is_token_mode = True
    settings.host = "https://taiga.example.com"
    settings.get_access_token_value.return_value = "access"
    settings.get_refresh_token_value.return_value = "refresh"
    settings.token_file = None
    settings.auto_refresh = True
    settings.token_refresh_margin = 60
    return settings


class TestDefaultSessionInitialization:
    def test_token_mode_creates_default_session(self):
        settings = token_settings()
        manager = MagicMock()
        wrapper = MagicMock()

        with (
            patch.object(src.server, "settings", settings),
            patch.object(src.server, "TokenManager", return_value=manager) as manager_class,
            patch.object(src.server, "TaigaClientWrapper", return_value=wrapper) as wrapper_class,
        ):
            src.server._initialize_default_session()

        manager_class.assert_called_once_with(
            api_url="https://taiga.example.com",
            access_token="access",
            refresh_token="refresh",
            token_file=None,
            auto_refresh=True,
            refresh_margin=60,
        )
        manager.initialize.assert_called_once()
        wrapper_class.assert_called_once_with(host="https://taiga.example.com")
        wrapper.login_with_token.assert_called_once_with(manager)
        assert src.server.active_sessions["default"] is wrapper

    def test_password_mode_still_works(self):
        settings = MagicMock()
        settings.is_token_mode = False
        settings.has_credentials = True
        settings.host = "https://taiga.example.com"
        settings.get_username_value.return_value = "alice"
        settings.get_password_value.return_value = "wonderland"
        wrapper = MagicMock()
        wrapper.login.return_value = True

        with (
            patch.object(src.server, "settings", settings),
            patch.object(src.server, "TaigaClientWrapper", return_value=wrapper),
        ):
            src.server._initialize_default_session()

        wrapper.login.assert_called_once_with(username="alice", password="wonderland")
        assert src.server.active_sessions["default"] is wrapper

    def test_no_credentials_creates_no_session(self):
        settings = MagicMock()
        settings.is_token_mode = False
        settings.has_credentials = False

        with patch.object(src.server, "settings", settings):
            src.server._initialize_default_session()

        assert src.server.active_sessions == {}

    def test_get_authenticated_client_renews_token_proactively(self):
        wrapper = MagicMock()
        wrapper.is_authenticated = True
        src.server.active_sessions["default"] = wrapper

        assert src.server._get_authenticated_client("default") is wrapper
        wrapper.token_manager.ensure_valid_token.assert_called_once_with()

    def test_get_authenticated_client_maps_refresh_failure_to_permission_error(self):
        wrapper = MagicMock()
        wrapper.is_authenticated = True
        wrapper.token_manager.ensure_valid_token.side_effect = TokenRefreshError(
            "Taiga token refresh failed (HTTP 401).", permanent=True, status_code=401
        )
        src.server.active_sessions["default"] = wrapper

        with pytest.raises(PermissionError, match="HTTP 401"):
            src.server._get_authenticated_client("default")

    def test_get_authenticated_client_skips_refresh_in_password_mode(self):
        wrapper = MagicMock()
        wrapper.is_authenticated = True
        wrapper.token_manager = None
        src.server.active_sessions["default"] = wrapper

        assert src.server._get_authenticated_client("default") is wrapper

    def test_get_default_session_message_mentions_token_mode(self):
        result = src.server.get_default_session()
        assert result["status"] == "unavailable"
        assert "TAIGA_TOKEN" in result["message"]
