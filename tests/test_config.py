"""Tests for configuration handling, including token authentication settings."""

import pytest
from pydantic import ValidationError

from src.config import TaigaSettings

_ENV_VARS = [
    "TAIGA_API_URL",
    "TAIGA_USERNAME",
    "TAIGA_PASSWORD",
    "TAIGA_AUTH_TYPE",
    "TAIGA_TOKEN",
    "TAIGA_REFRESH_TOKEN",
    "TAIGA_AUTO_REFRESH",
    "TAIGA_TOKEN_FILE",
    "TAIGA_TOKEN_REFRESH_MARGIN",
]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def make_settings(**overrides) -> TaigaSettings:
    return TaigaSettings(_env_file=None, **overrides)


class TestTaigaSettings:
    def test_defaults_keep_historical_behaviour(self):
        settings = make_settings()
        assert settings.auth_type == "normal"
        assert settings.is_token_mode is False
        assert settings.auto_refresh is True
        assert settings.token_refresh_margin == 60
        assert settings.token_file is None

    def test_token_mode_requires_a_token_source(self):
        with pytest.raises(ValidationError, match="Token authentication requires"):
            make_settings(auth_type="token")

    def test_token_mode_with_access_token(self):
        settings = make_settings(auth_type="token", access_token="secret-token")
        assert settings.is_token_mode is True
        assert settings.get_access_token_value() == "secret-token"

    def test_token_mode_with_refresh_token_only(self):
        settings = make_settings(auth_type="token", refresh_token="secret-refresh")
        assert settings.get_refresh_token_value() == "secret-refresh"

    def test_token_mode_with_token_file(self, tmp_path):
        settings = make_settings(auth_type="token", token_file=tmp_path / "tokens.json")
        assert settings.token_file == tmp_path / "tokens.json"

    def test_empty_token_file_means_disabled(self):
        settings = make_settings(token_file="")
        assert settings.token_file is None

    def test_negative_refresh_margin_is_rejected(self):
        with pytest.raises(ValidationError):
            make_settings(token_refresh_margin=-1)

    def test_credentials_helpers(self):
        settings = make_settings(username="alice", password="wonderland")
        assert settings.has_credentials is True
        assert settings.get_username_value() == "alice"
        assert settings.get_password_value() == "wonderland"

    def test_secret_values_are_not_plain_strings(self):
        settings = make_settings(access_token="secret-token")
        assert settings.access_token is not None
        assert "secret-token" not in repr(settings.access_token)

    def test_reads_token_configuration_from_environment(self, monkeypatch):
        monkeypatch.setenv("TAIGA_AUTH_TYPE", "token")
        monkeypatch.setenv("TAIGA_TOKEN", "env-token")
        monkeypatch.setenv("TAIGA_AUTO_REFRESH", "false")
        settings = TaigaSettings(_env_file=None)
        assert settings.is_token_mode is True
        assert settings.get_access_token_value() == "env-token"
        assert settings.auto_refresh is False
