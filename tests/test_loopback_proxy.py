from __future__ import annotations

import http.server
import importlib.util
import json
import threading
import urllib.request
from pathlib import Path

import pytest

from cli import chatroom_cli

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_HOOK_PATHS = {
    "antigravity_hook": "hooks/antigravity/chatroom_hook.py",
    "claude_hook": "hooks/claude/chatroom_hook.py",
}


def _load_client(client_kind: str):
    if client_kind == "cli":
        return chatroom_cli
    rel_path = _HOOK_PATHS[client_kind]
    spec = importlib.util.spec_from_file_location(f"test_{client_kind}", PROJECT_ROOT / rel_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _send_via_client(client_kind: str, base_url: str, path: str, monkeypatch: pytest.MonkeyPatch):
    if client_kind == "cli":
        return chatroom_cli.api_request("GET", path, base_url=base_url)
    monkeypatch.setenv("CHATROOM_URL", base_url)
    mod = _load_client(client_kind)
    fn = mod._http_json if client_kind == "antigravity_hook" else mod._http
    code, payload = fn("GET", path)
    assert code == 200
    return payload


class _LoopbackTargetHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/redirect-external":
            self.send_response(302)
            self.send_header("Location", "http://example.invalid/after-redirect")
            self.end_headers()
            return
        body = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


@pytest.fixture()
def loopback_target():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LoopbackTargetHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture()
def mock_proxy():
    seen: list[str] = []

    class _ProxyHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen.append(self.path)
            body = json.dumps({"via_proxy": True, "url": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProxyHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", seen
    finally:
        srv.shutdown()
        srv.server_close()


def _configure_proxy_env(monkeypatch: pytest.MonkeyPatch, proxy_url: str) -> None:
    monkeypatch.setenv("http_proxy", proxy_url)
    monkeypatch.setenv("https_proxy", proxy_url)
    monkeypatch.setenv("HTTP_PROXY", proxy_url)
    monkeypatch.setenv("HTTPS_PROXY", proxy_url)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)


@pytest.mark.parametrize("client_kind", ["cli", "antigravity_hook", "claude_hook"])
def test_is_loopback_host_variants(client_kind: str):
    mod = _load_client(client_kind)
    for host in ("127.0.0.1", "127.0.0.2", "localhost", "LOCALHOST.", "::1", "0:0:0:0:0:0:0:1"):
        assert mod._is_loopback_host(host) is True, f"{client_kind}: expected loopback for {host}"
    for host in (None, "", "example.com", "192.168.1.1", "10.0.0.1", "not-localhost"):
        assert mod._is_loopback_host(host) is False, f"{client_kind}: expected non-loopback for {host}"


@pytest.mark.parametrize("client_kind", ["cli", "antigravity_hook", "claude_hook"])
def test_loopback_bypasses_system_proxy(
    client_kind: str, loopback_target: str, mock_proxy, monkeypatch: pytest.MonkeyPatch
):
    proxy_url, proxy_seen = mock_proxy
    _configure_proxy_env(monkeypatch, proxy_url)

    payload = _send_via_client(client_kind, loopback_target, "/api/health", monkeypatch)
    assert payload == {"ok": True, "path": "/api/health"}
    assert proxy_seen == []

    if client_kind == "cli":
        assert chatroom_cli._check_server_health(loopback_target) is True
        req = urllib.request.Request(loopback_target + "/api/health", method="GET")
        with chatroom_cli._urlopen(req, timeout=None) as resp:
            assert resp.status == 200
        assert proxy_seen == []


@pytest.mark.parametrize("client_kind", ["cli", "antigravity_hook", "claude_hook"])
def test_non_loopback_request_uses_system_proxy(
    client_kind: str, mock_proxy, monkeypatch: pytest.MonkeyPatch
):
    proxy_url, proxy_seen = mock_proxy
    _configure_proxy_env(monkeypatch, proxy_url)

    payload = _send_via_client(client_kind, "http://example.invalid", "/api/health", monkeypatch)
    assert payload == {"via_proxy": True, "url": "http://example.invalid/api/health"}
    assert proxy_seen == ["http://example.invalid/api/health"]


@pytest.mark.parametrize("client_kind", ["cli", "antigravity_hook", "claude_hook"])
def test_loopback_302_redirect_to_external_uses_system_proxy(
    client_kind: str, loopback_target: str, mock_proxy, monkeypatch: pytest.MonkeyPatch
):
    proxy_url, proxy_seen = mock_proxy
    _configure_proxy_env(monkeypatch, proxy_url)

    payload = _send_via_client(client_kind, loopback_target, "/redirect-external", monkeypatch)
    assert payload == {"via_proxy": True, "url": "http://example.invalid/after-redirect"}
    assert proxy_seen == ["http://example.invalid/after-redirect"]
