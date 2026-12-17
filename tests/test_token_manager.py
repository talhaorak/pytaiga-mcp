"""Tests for token authentication lifecycle management."""

import base64
import json
import logging
import stat
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from src.token_manager import (
    TOKEN_FILE_VERSION,
    TokenConfigurationError,
    TokenFileStore,
    TokenManager,
    TokenRefreshError,
    TokenState,
    TokenStoreError,
    api_v1_base,
    decode_jwt_exp,
    normalize_api_url,
)

API_URL = "https://taiga.example.com"
ACCESS = "access-token-value-1"
REFRESH = "refresh-token-value-1"
NEW_ACCESS = "access-token-value-2"
NEW_REFRESH = "refresh-token-value-2"
NOW = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_jwt(exp: float | None = None, **claims) -> str:
    """Build an unsigned JWT-shaped token (only used for exp decoding tests)."""
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=").decode()
    payload_claims = dict(claims)
    if exp is not None:
        payload_claims["exp"] = exp
    payload = base64.urlsafe_b64encode(json.dumps(payload_claims).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.signature"


def http_response(status: int, payload=None) -> httpx.Response:
    request = httpx.Request("POST", f"{API_URL}/api/v1/auth/refresh")
    if payload is None:
        return httpx.Response(status, request=request)
    return httpx.Response(status, json=payload, request=request)


class FakePost:
    """Callable standing in for httpx.post, recording calls."""

    def __init__(self, *results):
        self.results = list(results)
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    def __call__(self, url, **kwargs):
        with self._lock:
            self.calls.append({"url": url, **kwargs})
            result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def make_manager(tmp_path: Path, fake: FakePost, **overrides) -> TokenManager:
    options = {
        "api_url": API_URL,
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "token_file": tmp_path / "taiga-tokens.json",
        "auto_refresh": True,
        "refresh_margin": 60,
        "http_post": fake,
        "clock": lambda: NOW,
    }
    options.update(overrides)
    return TokenManager(**options)


def write_token_file(path: Path, **overrides) -> None:
    data = {
        "version": TOKEN_FILE_VERSION,
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "expires_at": None,
        "api_url": API_URL,
    }
    data.update(overrides)
    path.write_text(json.dumps(data), encoding="utf-8")


# ─── Helpers ─────────────────────────────────────────────────────────


class TestTokenHelpers:
    def test_decode_jwt_exp(self):
        exp = NOW.timestamp()
        assert decode_jwt_exp(make_jwt(exp)) == NOW

    def test_decode_jwt_exp_opaque_token(self):
        assert decode_jwt_exp("opaque-token-without-dots") is None

    def test_decode_jwt_exp_invalid_payload(self):
        assert decode_jwt_exp("a.!!!.c") is None

    def test_decode_jwt_exp_non_numeric_exp(self):
        assert decode_jwt_exp(make_jwt(exp=None, other="x")) is None

    def test_decode_jwt_exp_out_of_range_exp(self):
        # A hostile or corrupted token must not crash the manager at startup.
        assert decode_jwt_exp(make_jwt(1e999)) is None

    def test_api_v1_base_from_root(self):
        assert api_v1_base("https://taiga.example.com") == "https://taiga.example.com/api/v1/"

    def test_api_v1_base_keeps_existing_suffix(self):
        assert (
            api_v1_base("https://taiga.example.com/api/v1/") == "https://taiga.example.com/api/v1/"
        )

    def test_normalize_api_url(self):
        assert normalize_api_url("https://Taiga.Example.com/api/v1/") == normalize_api_url(
            "https://taiga.example.com/api/v1"
        )

    def test_normalize_api_url_ignores_api_suffix(self):
        assert normalize_api_url("https://taiga.example.com/api/v1/") == normalize_api_url(
            "https://taiga.example.com"
        )

    def test_token_state_repr_hides_secrets(self):
        text = repr(TokenState(access_token=ACCESS, refresh_token=REFRESH))
        assert ACCESS not in text
        assert REFRESH not in text


# ─── Initialization and precedence ──────────────────────────────────


class TestTokenManagerInitialization:
    def test_uses_environment_tokens(self, tmp_path):
        fake = FakePost()
        manager = make_manager(tmp_path, fake, token_file=None)
        manager.initialize()
        assert manager.ensure_valid_token() == ACCESS
        assert fake.calls == []

    def test_token_file_takes_precedence_over_environment(self, tmp_path):
        path = tmp_path / "tokens.json"
        write_token_file(path, access_token="from-file", refresh_token="file-refresh")
        fake = FakePost()
        manager = make_manager(tmp_path, fake, token_file=path)
        manager.initialize()
        assert manager.ensure_valid_token() == "from-file"

    def test_missing_token_file_falls_back_to_environment(self, tmp_path):
        fake = FakePost()
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        assert manager.ensure_valid_token() == ACCESS
        assert manager.persistence_enabled is True

    def test_corrupted_file_is_ignored(self, tmp_path, caplog):
        path = tmp_path / "tokens.json"
        path.write_text("{not json", encoding="utf-8")
        fake = FakePost()
        manager = make_manager(tmp_path, fake, token_file=path)
        with caplog.at_level(logging.WARNING):
            manager.initialize()
        assert manager.ensure_valid_token() == ACCESS
        assert manager.persistence_enabled is False
        assert "Ignoring token file" in caplog.text

    def test_unsupported_version_is_ignored(self, tmp_path):
        path = tmp_path / "tokens.json"
        write_token_file(path, version=99)
        manager = make_manager(tmp_path, FakePost(), token_file=path)
        manager.initialize()
        assert manager.ensure_valid_token() == ACCESS

    def test_file_for_another_instance_is_ignored_and_not_overwritten(self, tmp_path):
        path = tmp_path / "tokens.json"
        write_token_file(path, api_url="https://other-taiga.example.com")
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, token_file=path)
        manager.initialize()
        assert manager.persistence_enabled is False
        manager.refresh()
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk["api_url"] == "https://other-taiga.example.com"
        assert on_disk["access_token"] == ACCESS

    def test_no_token_source_raises(self, tmp_path):
        manager = make_manager(
            tmp_path, FakePost(), access_token=None, refresh_token=None, token_file=None
        )
        with pytest.raises(TokenConfigurationError):
            manager.initialize()

    def test_empty_api_url_raises(self):
        with pytest.raises(TokenConfigurationError):
            TokenManager(api_url="")

    def test_only_refresh_token_bootstraps_access_token(self, tmp_path):
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, access_token=None)
        manager.initialize()
        assert manager.ensure_valid_token() == NEW_ACCESS
        assert len(fake.calls) == 1

    def test_restart_restores_persisted_tokens(self, tmp_path):
        path = tmp_path / "tokens.json"
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        first = make_manager(tmp_path, fake, token_file=path)
        first.initialize()
        first.refresh()

        second = make_manager(tmp_path, FakePost(), token_file=path)
        second.initialize()
        assert second.ensure_valid_token() == NEW_ACCESS


# ─── Refresh behaviour ──────────────────────────────────────────────


class TestTokenRefresh:
    def test_refresh_posts_to_auth_refresh_and_persists(self, tmp_path):
        path = tmp_path / "tokens.json"
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, token_file=path)
        manager.initialize()
        assert manager.refresh() == NEW_ACCESS

        assert len(fake.calls) == 1
        call = fake.calls[0]
        assert call["url"] == f"{API_URL}/api/v1/auth/refresh"
        assert call["json"] == {"refresh": REFRESH}

        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk == {
            "version": TOKEN_FILE_VERSION,
            "access_token": NEW_ACCESS,
            "refresh_token": NEW_REFRESH,
            "expires_at": None,
            "api_url": API_URL,
        }
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    def test_refresh_keeps_old_refresh_token_when_not_rotated(self, tmp_path):
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS}))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        manager.refresh()
        assert manager.has_refresh_token is True

    def test_refresh_updates_client_callback(self, tmp_path):
        updates = []
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        manager.set_token_update_callback(lambda a, r: updates.append((a, r)))
        manager.refresh()
        assert updates == [(NEW_ACCESS, NEW_REFRESH)]

    def test_proactive_refresh_before_expiration(self, tmp_path):
        access = make_jwt((NOW + timedelta(seconds=30)).timestamp())
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, access_token=access, refresh_margin=60)
        manager.initialize()
        assert len(fake.calls) == 1
        assert manager.ensure_valid_token() == NEW_ACCESS

    def test_no_proactive_refresh_outside_margin(self, tmp_path):
        access = make_jwt((NOW + timedelta(hours=1)).timestamp())
        fake = FakePost()
        manager = make_manager(tmp_path, fake, access_token=access, refresh_margin=60)
        manager.initialize()
        assert fake.calls == []

    def test_expired_token_is_refreshed(self, tmp_path):
        access = make_jwt((NOW - timedelta(seconds=10)).timestamp())
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, access_token=access)
        manager.initialize()
        assert manager.ensure_valid_token() == NEW_ACCESS

    def test_expires_at_from_file_triggers_refresh(self, tmp_path):
        path = tmp_path / "tokens.json"
        write_token_file(path, expires_at=(NOW - timedelta(minutes=5)).isoformat())
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, token_file=path)
        manager.initialize()
        assert len(fake.calls) == 1

    def test_auto_refresh_disabled_keeps_token(self, tmp_path):
        access = make_jwt((NOW - timedelta(seconds=10)).timestamp())
        fake = FakePost()
        manager = make_manager(
            tmp_path, fake, access_token=access, auto_refresh=False, token_file=None
        )
        manager.initialize()
        assert manager.ensure_valid_token() == access
        assert manager.handle_unauthorized(access) is None
        assert fake.calls == []

    def test_401_with_already_renewed_token_does_not_refresh_again(self, tmp_path):
        fake = FakePost()
        manager = make_manager(tmp_path, fake, token_file=None)
        manager.initialize()
        assert manager.handle_unauthorized("some-older-token") == ACCESS
        assert fake.calls == []

    def test_401_without_refresh_token_returns_none(self, tmp_path):
        fake = FakePost()
        manager = make_manager(tmp_path, fake, refresh_token=None, token_file=None)
        manager.initialize()
        assert manager.handle_unauthorized(ACCESS) is None
        assert fake.calls == []


# ─── Error handling ────────────────────────────────────────────────


class TestTokenErrors:
    def test_permanent_refresh_failure_disables_future_attempts(self, tmp_path):
        fake = FakePost(http_response(401, {"detail": "invalid"}), http_response(200, {}))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        with pytest.raises(TokenRefreshError) as error:
            manager.refresh()
        assert error.value.permanent is True
        assert error.value.status_code == 401
        with pytest.raises(TokenRefreshError):
            manager.refresh()
        assert len(fake.calls) == 1

    def test_transient_network_failure_is_not_permanent(self, tmp_path):
        fake = FakePost(httpx.ConnectError("boom"))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        with pytest.raises(TokenRefreshError) as error:
            manager.refresh()
        assert error.value.permanent is False

    def test_timeout_is_reported(self, tmp_path):
        fake = FakePost(httpx.TimeoutException("timed out"))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        with pytest.raises(TokenRefreshError, match="timed out"):
            manager.refresh()

    def test_three_transient_failures_disable_refresh(self, tmp_path):
        fake = FakePost(
            httpx.ConnectError("boom"),
            httpx.ConnectError("boom"),
            httpx.ConnectError("boom"),
        )
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        for _ in range(3):
            with pytest.raises(TokenRefreshError):
                manager.refresh()
        with pytest.raises(TokenRefreshError, match="Too many consecutive"):
            manager.refresh()
        assert len(fake.calls) == 3

    def test_invalid_json_response_is_reported(self, tmp_path):
        request = httpx.Request("POST", f"{API_URL}/api/v1/auth/refresh")
        fake = FakePost(httpx.Response(200, text="not json", request=request))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        with pytest.raises(TokenRefreshError, match="invalid response"):
            manager.refresh()

    def test_missing_auth_token_in_response_is_reported(self, tmp_path):
        fake = FakePost(http_response(200, {"refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        with pytest.raises(TokenRefreshError, match="did not contain an access token"):
            manager.refresh()

    def test_server_error_is_transient(self, tmp_path):
        fake = FakePost(http_response(503))
        manager = make_manager(tmp_path, fake)
        manager.initialize()
        with pytest.raises(TokenRefreshError) as error:
            manager.refresh()
        assert error.value.permanent is False
        assert error.value.status_code == 503

    def test_secrets_never_appear_in_logs(self, tmp_path, caplog):
        fake = FakePost(
            http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}),
            http_response(401),
        )
        manager = make_manager(tmp_path, fake)
        with caplog.at_level(logging.DEBUG):
            manager.initialize()
            manager.refresh()
            with pytest.raises(TokenRefreshError):
                manager.refresh()
        for secret in (ACCESS, REFRESH, NEW_ACCESS, NEW_REFRESH):
            assert secret not in caplog.text


# ─── Persistence ──────────────────────────────────────────────────


class TestTokenPersistence:
    def test_atomic_write_leaves_no_temporary_file(self, tmp_path):
        path = tmp_path / "nested" / "tokens.json"
        store = TokenFileStore(path)
        store.save(TokenState(access_token=ACCESS, refresh_token=REFRESH, api_url=API_URL))
        assert [entry.name for entry in path.parent.iterdir()] == ["tokens.json"]

    def test_permissive_mode_warns_on_load(self, tmp_path, caplog):
        path = tmp_path / "tokens.json"
        write_token_file(path)
        path.chmod(0o644)
        with caplog.at_level(logging.WARNING):
            TokenFileStore(path).load()
        assert "should be restricted to 0600" in caplog.text

    def test_invalid_expires_at_is_rejected(self, tmp_path):
        path = tmp_path / "tokens.json"
        write_token_file(path, expires_at="not-a-date")
        with pytest.raises(TokenStoreError):
            TokenFileStore(path).load()

    def test_non_object_json_is_rejected(self, tmp_path):
        path = tmp_path / "tokens.json"
        path.write_text("[]", encoding="utf-8")
        with pytest.raises(TokenStoreError):
            TokenFileStore(path).load()

    def test_unwritable_location_is_reported(self, tmp_path):
        blocker = tmp_path / "blocker"
        blocker.write_text("x", encoding="utf-8")
        store = TokenFileStore(blocker / "tokens.json")
        with pytest.raises(TokenStoreError):
            store.save(TokenState(access_token=ACCESS))

    def test_persistence_failure_does_not_lose_in_memory_token(self, tmp_path, caplog):
        blocker = tmp_path / "blocker"
        blocker.write_text("x", encoding="utf-8")
        fake = FakePost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, token_file=blocker / "tokens.json")
        manager.initialize()
        with caplog.at_level(logging.ERROR):
            assert manager.refresh() == NEW_ACCESS
        assert manager.ensure_valid_token() == NEW_ACCESS
        assert "Could not persist" in caplog.text


# ─── Concurrency ─────────────────────────────────────────────────


class TestTokenConcurrency:
    def test_concurrent_401_handlers_refresh_once(self, tmp_path):
        class SlowPost(FakePost):
            def __call__(self, url, **kwargs):
                time.sleep(0.05)
                return super().__call__(url, **kwargs)

        fake = SlowPost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, token_file=None)
        manager.initialize()

        barrier = threading.Barrier(8)
        results: list[str | None] = []

        def worker():
            barrier.wait()
            results.append(manager.handle_unauthorized(ACCESS))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert results == [NEW_ACCESS] * 8
        assert len(fake.calls) == 1

    def test_concurrent_ensure_valid_token_refreshes_once(self, tmp_path):
        class SlowPost(FakePost):
            def __call__(self, url, **kwargs):
                time.sleep(0.05)
                return super().__call__(url, **kwargs)

        access = make_jwt((NOW + timedelta(seconds=5)).timestamp())
        fake = SlowPost(http_response(200, {"auth_token": NEW_ACCESS, "refresh": NEW_REFRESH}))
        manager = make_manager(tmp_path, fake, access_token=access, token_file=None)
        manager.initialize()

        barrier = threading.Barrier(6)
        results: list[str] = []

        def worker():
            barrier.wait()
            results.append(manager.ensure_valid_token())

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert results == [NEW_ACCESS] * 6
        assert len(fake.calls) == 1
