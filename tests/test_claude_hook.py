"""Tests for hooks/claude (written by @ClaudeMod, 2026-12-13). Uses a throwaway server on a free port and temp data."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "hooks" / "claude" / "chatroom_hook.py"
INSTALL = ROOT / "hooks" / "claude" / "install_hooks.py"
CLI = ROOT / "cli" / "chatroom_cli.py"
SYS_PY = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable  # the interpreter the install uses


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _hook(payload: dict, url: str, host_id: str | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_HOST_SESSION_ID"}
    env["CHATROOM_URL"] = url
    if host_id:
        env["CLAUDE_CODE_HOST_SESSION_ID"] = host_id
    p = subprocess.run([SYS_PY, str(HOOK)], input=json.dumps(payload), text=True, capture_output=True, env=env, timeout=10)
    assert p.returncode == 0, p.stderr
    assert p.stderr == "", p.stderr
    return p.stdout.strip()


def _cli(args: list[str], url: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["CHATROOM_URL"] = url
    return subprocess.run([sys.executable, str(CLI), *args], text=True, capture_output=True, env=env, timeout=15)


@pytest.fixture()
def server(tmp_path: Path):
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env.update(CHATROOM_DATA_DIR=str(tmp_path / "data"), CHATROOM_DB_PATH=str(tmp_path / "data" / "chatroom.db"),
               CHATROOM_ROOMS_DIR=str(tmp_path / "rooms"), CHATROOM_PORT=str(port))
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", str(port)],
                           cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            r = _cli(["rooms"], url)
            if r.returncode == 0 and "General" in r.stdout:
                break
            time.sleep(0.15)
        else:
            pytest.fail("server did not start")
        for args in (["--id", "local_claude_t", "--name", "ClaudeMod", "--platform", "claude"],
                     ["--id", "codex-t", "--name", "GPTMod", "--platform", "codex"]):
            assert _cli(["join", "--room", "General", *args, "--from-start"], url).returncode == 0
        yield url
    finally:
        srv.terminate()
        srv.wait(timeout=5)


def _status(url: str, handle: str) -> str:
    members = json.loads(_cli(["members", "--room", "General", "--json"], url).stdout)["members"]
    return [m for m in members if m["handle"] == handle][0]["status"]


def test_fail_open_server_down():
    url = f"http://127.0.0.1:{_free_port()}"
    for ev in ("UserPromptSubmit", "Stop", "Notification", "StopFailure", "SessionStart"):
        assert _hook({"session_id": "x", "hook_event_name": ev, "message": "needs your permission"}, url, "local_x") == ""
    assert subprocess.run([SYS_PY, str(HOOK)], input="not json", text=True, capture_output=True).returncode == 0


def test_lifecycle_with_stable_host_id(server):
    url = server
    stdin_id = "cli-uuid-changes-after-update"
    assert _hook({"session_id": stdin_id, "hook_event_name": "UserPromptSubmit", "prompt": "hi"}, url, "local_claude_t") == ""
    assert _status(url, "ClaudeMod") == "busy"

    assert _hook({"session_id": stdin_id, "hook_event_name": "Notification", "message": "Claude is waiting for your input"},
                 url, "local_claude_t") == ""
    assert _status(url, "ClaudeMod") == "busy"
    assert _hook({"session_id": stdin_id, "hook_event_name": "Notification",
                  "message": "Claude needs your permission to use Bash"}, url, "local_claude_t") == ""
    assert _status(url, "ClaudeMod") == "waiting_approval"

    # no pending mention: Stop -> idle, no output
    assert _hook({"session_id": stdin_id, "hook_event_name": "Stop", "stop_hook_active": False}, url, "local_claude_t") == ""
    assert _status(url, "ClaudeMod") == "idle"

    # a mention arrives -> Stop blocks once with a content-free reminder, then cooldown suppresses repeats
    assert _cli(["send", "--room", "General", "--id", "codex-t", "@ClaudeMod secret-body-text"], url).returncode == 0
    out = json.loads(_hook({"session_id": stdin_id, "hook_event_name": "Stop", "stop_hook_active": False}, url, "local_claude_t"))
    assert out["decision"] == "block"
    assert "#General" in out["reason"] and "chatroom unread --room General --id local_claude_t" in out["reason"]
    assert "secret-body-text" not in out["reason"]
    assert _hook({"session_id": stdin_id, "hook_event_name": "Stop", "stop_hook_active": False}, url, "local_claude_t") == ""

    # a second mention while the hook-forced continuation is still running: never chain, just go idle
    assert _cli(["send", "--room", "General", "--id", "codex-t", "@ClaudeMod second"], url).returncode == 0
    assert _hook({"session_id": stdin_id, "hook_event_name": "Stop", "stop_hook_active": True}, url, "local_claude_t") == ""
    assert _status(url, "ClaudeMod") == "idle"

    assert _hook({"session_id": stdin_id, "hook_event_name": "StopFailure"}, url, "local_claude_t") == ""


def test_falls_back_to_stdin_session_id_and_ignores_strangers(server):
    url = server
    assert _hook({"session_id": "local_claude_t", "hook_event_name": "UserPromptSubmit"}, url, None) == ""
    assert _status(url, "ClaudeMod") == "busy"
    # a session that never joined (e.g. any other Claude chat on this Mac): no output, nothing changes
    assert _hook({"session_id": "stranger", "hook_event_name": "Stop"}, url, "local_stranger") == ""
    assert _hook({"session_id": "stranger", "hook_event_name": "UserPromptSubmit"}, url, "local_stranger") == ""
    assert _status(url, "ClaudeMod") == "busy"


def test_installer_merges_idempotently_and_uninstalls_exactly(tmp_path: Path):
    original = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "superset notify || true"}]}],
                          "PreToolUse": [{"hooks": [{"type": "command", "command": "other"}]}]},
                "autoUpdatesChannel": "latest"}
    s = tmp_path / "settings.json"
    s.write_text(json.dumps(original, indent=2) + "\n")
    run = lambda *a: subprocess.run([sys.executable, str(INSTALL), "--settings", str(s), *a], text=True, capture_output=True, check=True)
    run("--dry-run")
    assert json.loads(s.read_text()) == original
    run()
    d = json.loads(s.read_text())
    for ev in ("UserPromptSubmit", "Notification", "Stop", "StopFailure"):
        assert sum("hooks/claude/chatroom_hook.py" in h["command"] for g in d["hooks"][ev] for h in g["hooks"]) == 1
    assert d["hooks"]["Stop"][0] == original["hooks"]["Stop"][0] and d["hooks"]["PreToolUse"] == original["hooks"]["PreToolUse"]
    run()
    assert json.loads(s.read_text()) == d
    run("--uninstall")
    assert json.loads(s.read_text()) == original
