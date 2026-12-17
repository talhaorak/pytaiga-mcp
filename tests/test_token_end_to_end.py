"""End-to-end token authentication test against a local fake Taiga server.

This exercises the real requests-based pytaigaclient client, the 401 replay
session and the TokenManager together, without any external network access.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pytaigaclient.exceptions import TaigaException

from src.taiga_client import TaigaClientWrapper
from src.token_manager import TokenManager


class FakeTaigaHandler(BaseHTTPRequestHandler):
    """Minimal Taiga API: projects, users/me and auth/refresh."""

    valid_access_tokens: set[str] = set()
    current_refresh_token: str = ""
    refresh_count: int = 0
    refresh_attempts: int = 0
    lock = threading.Lock()

    def log_message(self, *args):  # keep test output clean
        pass

    def _send_json(self, status: int, payload) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _is_authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        with self.lock:
            return scheme.lower() == "bearer" and token in self.valid_access_tokens

    def do_GET(self):  # noqa: N802 - http.server API
        if not self._is_authorized():
            self._send_json(401, {"detail": "Invalid token"})
            return
        if self.path.startswith("/api/v1/projects"):
            self._send_json(200, [{"id": 7, "name": "Demo", "slug": "demo"}])
            return
        if self.path.startswith("/api/v1/users/me"):
            self._send_json(200, {"username": "tester"})
            return
        self._send_json(404, {"detail": "Not found"})

    def do_POST(self):  # noqa: N802 - http.server API
        if self.path != "/api/v1/auth/refresh":
            self._send_json(404, {"detail": "Not found"})
            return
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        with self.lock:
            type(self).refresh_attempts += 1
            if payload.get("refresh") != self.current_refresh_token:
                self._send_json(401, {"detail": "Invalid refresh token"})
                return
            type(self).refresh_count += 1
            new_access = f"access-{self.refresh_count}"
            new_refresh = f"refresh-{self.refresh_count + 1}"
            type(self).valid_access_tokens = {new_access}
            type(self).current_refresh_token = new_refresh
        self._send_json(200, {"auth_token": new_access, "refresh": new_refresh})


@pytest.fixture
def fake_taiga():
    FakeTaigaHandler.valid_access_tokens = set()
    FakeTaigaHandler.current_refresh_token = "refresh-1"
    FakeTaigaHandler.refresh_count = 0
    FakeTaigaHandler.refresh_attempts = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeTaigaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def make_manager(api_url: str, token_file: Path, refresh_token: str = "refresh-1"):
    return TokenManager(
        api_url=api_url,
        access_token="expired-access",
        refresh_token=refresh_token,
        token_file=token_file,
        auto_refresh=True,
        refresh_margin=60,
    )


@pytest.mark.parametrize("api_suffix", ["", "/api/v1"])
def test_401_is_refreshed_replayed_and_persisted(fake_taiga, tmp_path, api_suffix):
    api_url = fake_taiga + api_suffix
    token_file = tmp_path / "tokens.json"
    manager = make_manager(api_url, token_file)
    manager.initialize()
    wrapper = TaigaClientWrapper(host=api_url)
    wrapper.login_with_token(manager)

    projects = wrapper.api.projects.list()

    assert projects == [{"id": 7, "name": "Demo", "slug": "demo"}]
    assert FakeTaigaHandler.refresh_count == 1
    persisted = json.loads(token_file.read_text(encoding="utf-8"))
    assert persisted["access_token"] == "access-1"
    assert persisted["refresh_token"] == "refresh-2"

    # The renewed token is reused: no second refresh.
    wrapper.api.projects.list()
    assert FakeTaigaHandler.refresh_count == 1


def test_concurrent_401s_share_a_single_refresh(fake_taiga, tmp_path):
    manager = make_manager(fake_taiga, tmp_path / "tokens.json")
    manager.initialize()
    wrapper = TaigaClientWrapper(host=fake_taiga)
    wrapper.login_with_token(manager)

    barrier = threading.Barrier(6)
    results, errors = [], []

    def worker():
        barrier.wait()
        try:
            results.append(wrapper.api.projects.list())
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 6
    assert FakeTaigaHandler.refresh_count == 1


def test_revoked_refresh_token_raises_without_retry_loop(fake_taiga, tmp_path):
    manager = make_manager(fake_taiga, tmp_path / "tokens.json", refresh_token="revoked")
    manager.initialize()
    wrapper = TaigaClientWrapper(host=fake_taiga)
    wrapper.login_with_token(manager)

    with pytest.raises(TaigaException):
        wrapper.api.projects.list()

    # Exactly one refresh attempt: no loop.
    assert FakeTaigaHandler.refresh_attempts == 1
