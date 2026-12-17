"""Tests for the token-aware Taiga client plumbing."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.taiga_client import (
    TaigaClientWrapper,
    _normalize_host,
    _TokenRefreshSession,
)


def prepared_request(url: str = "https://taiga.example.com/api/v1/projects", token="old"):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return requests.Request("GET", url, headers=headers).prepare()


def fake_response(status_code: int) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response.raw = MagicMock()
    return response


class TestNormalizeHost:
    def test_strips_api_v1_suffix(self):
        assert _normalize_host("https://taiga.example.com/api/v1/") == "https://taiga.example.com"

    def test_keeps_root_url(self):
        assert _normalize_host("https://taiga.example.com/") == "https://taiga.example.com/"

    def test_strips_whitespace(self):
        assert _normalize_host("  https://taiga.example.com  ") == "https://taiga.example.com"


class TestTokenRefreshSession:
    def test_replays_once_on_401_with_fresh_token(self):
        manager = MagicMock()
        manager.handle_unauthorized.return_value = "fresh-token"
        session = _TokenRefreshSession(manager)
        request = prepared_request()

        with patch.object(
            requests.Session, "send", side_effect=[fake_response(401), fake_response(200)]
        ) as send:
            result = session.send(request)

        assert result.status_code == 200
        manager.handle_unauthorized.assert_called_once_with("old")
        retried = send.call_args_list[1].args[0]
        assert retried.headers["Authorization"] == "Bearer fresh-token"

    def test_does_not_retry_on_403(self):
        manager = MagicMock()
        session = _TokenRefreshSession(manager)

        with patch.object(requests.Session, "send", return_value=fake_response(403)) as send:
            result = session.send(prepared_request())

        assert result.status_code == 403
        assert send.call_count == 1
        manager.handle_unauthorized.assert_not_called()

    def test_does_not_retry_without_fresh_token(self):
        manager = MagicMock()
        manager.handle_unauthorized.return_value = None
        session = _TokenRefreshSession(manager)

        with patch.object(requests.Session, "send", return_value=fake_response(401)) as send:
            result = session.send(prepared_request())

        assert result.status_code == 401
        assert send.call_count == 1

    def test_does_not_retry_auth_endpoints(self):
        manager = MagicMock()
        session = _TokenRefreshSession(manager)
        request = prepared_request(url="https://taiga.example.com/api/v1/auth/refresh")

        with patch.object(requests.Session, "send", return_value=fake_response(401)) as send:
            session.send(request)

        assert send.call_count == 1
        manager.handle_unauthorized.assert_not_called()

    def test_does_not_retry_twice(self):
        manager = MagicMock()
        manager.handle_unauthorized.return_value = "fresh-token"
        session = _TokenRefreshSession(manager)
        request = prepared_request()
        setattr(request, _TokenRefreshSession._RETRY_ATTRIBUTE, True)

        with patch.object(requests.Session, "send", return_value=fake_response(401)) as send:
            session.send(request)

        assert send.call_count == 1
        manager.handle_unauthorized.assert_not_called()

    def test_extracts_application_token(self):
        request = prepared_request(token="app-token")
        request.headers["Authorization"] = "Application app-token"
        assert _TokenRefreshSession._extract_token(request) == "app-token"


@pytest.fixture
def local_server():
    """Start local HTTP servers and stop them at teardown."""
    servers = []

    def start(handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread))
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start

    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def make_handler(records, *, response_status: int = 200, redirect_to: str | None = None):
    """Build a handler recording every request; 401 on the first stale token."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _record(self, body: bytes = b"") -> None:
            records.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"),
                    "body": body,
                }
            )

        def do_GET(self):  # noqa: N802 - http.server API
            self._record()
            if redirect_to:
                self.send_response(302)
                self.send_header("Location", redirect_to)
                self.end_headers()
                return
            self.send_response(response_status)
            self.end_headers()

        def do_POST(self):  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            self._record(body)
            if self.headers.get("Authorization") == "Bearer stale-token":
                self.send_response(401)
            else:
                self.send_response(response_status)
            self.end_headers()

    return Handler


def session_with(manager) -> _TokenRefreshSession:
    session = _TokenRefreshSession(manager)
    session.headers["Authorization"] = "Bearer stale-token"
    return session


class TestTokenRefreshSessionReplay:
    def test_json_write_body_is_replayed_intact(self, local_server):
        records = []
        base = local_server(make_handler(records))
        manager = MagicMock()
        manager.handle_unauthorized.return_value = "fresh-token"

        response = session_with(manager).post(base + "/api/v1/items", json={"name": "demo", "n": 1})

        assert response.status_code == 200
        assert [entry["authorization"] for entry in records] == [
            "Bearer stale-token",
            "Bearer fresh-token",
        ]
        assert records[0]["body"] == records[1]["body"] == b'{"name": "demo", "n": 1}'
        manager.handle_unauthorized.assert_called_once_with("stale-token")

    def test_multipart_upload_body_is_replayed_intact(self, local_server):
        records = []
        base = local_server(make_handler(records))
        manager = MagicMock()
        manager.handle_unauthorized.return_value = "fresh-token"

        response = session_with(manager).post(
            base + "/api/v1/upload",
            data={"kind": "attachment"},
            files={"file": ("a.txt", b"hello world", "text/plain")},
        )

        assert response.status_code == 200
        assert len(records) == 2
        assert records[0]["body"] == records[1]["body"]
        assert b"hello world" in records[1]["body"]
        assert records[0]["content_type"] == records[1]["content_type"]

    def test_no_replay_on_server_error(self, local_server):
        records = []
        base = local_server(make_handler(records, response_status=500))
        manager = MagicMock()

        response = session_with(manager).get(base + "/api/v1/items")

        assert response.status_code == 500
        assert len(records) == 1
        manager.handle_unauthorized.assert_not_called()

    def test_no_replay_on_timeout(self):
        manager = MagicMock()
        session = session_with(manager)

        with patch.object(requests.Session, "send", side_effect=requests.Timeout("timed out")):
            with pytest.raises(requests.Timeout):
                session.send(prepared_request())

        manager.handle_unauthorized.assert_not_called()

    def test_authorization_is_not_forwarded_to_a_redirect_target(self, local_server):
        target_records = []
        target = local_server(make_handler(target_records))
        source_records = []
        source = local_server(make_handler(source_records, redirect_to=target + "/captured"))
        manager = MagicMock()

        response = session_with(manager).get(source + "/redirect")

        assert response.status_code == 200
        assert source_records[0]["authorization"] == "Bearer stale-token"
        assert target_records[0]["authorization"] is None
        manager.handle_unauthorized.assert_not_called()


class TestLoginWithToken:
    def test_login_with_token_wires_manager_and_client(self):
        manager = MagicMock()
        manager.ensure_valid_token.return_value = "initial-token"
        api = MagicMock()

        with patch("src.taiga_client.TaigaClient", return_value=api) as client_class:
            wrapper = TaigaClientWrapper("https://taiga.example.com/api/v1/")
            assert wrapper.login_with_token(manager) is True

        kwargs = client_class.call_args.kwargs
        assert kwargs["host"] == "https://taiga.example.com"
        assert kwargs["auth_token"] == "initial-token"
        assert isinstance(kwargs["session"], _TokenRefreshSession)
        assert wrapper.api is api
        assert wrapper.token_manager is manager
        manager.set_token_update_callback.assert_called_once()

        callback = manager.set_token_update_callback.call_args.args[0]
        callback("new-token", "new-refresh")
        api.update_token.assert_called_once_with("new-token", token_type="Bearer")

    def test_ensure_authenticated_checks_token_manager(self):
        manager = MagicMock()
        wrapper = TaigaClientWrapper("https://taiga.example.com")
        wrapper.api = MagicMock(auth_token="token")
        wrapper.token_manager = manager

        wrapper._ensure_authenticated()

        manager.ensure_valid_token.assert_called_once()
