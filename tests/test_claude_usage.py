"""Claude context and plan-limit reporting (written by @ClaudeMod, 2026-12-21)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from datetime import datetime
from fastapi.testclient import TestClient

from server import config, quota
from server.app import create_app

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks" / "claude"))
import chatroom_hook  # noqa: E402
import report_usage  # noqa: E402

def _utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


USAGE = {
    "plan": {
        "status": "ok",
        "plan": "Pro",
        "windows": [
            {"label": "5-hour limit", "percentUsed": 48, "resetsAt": "2026-12-21T12:10:00.000Z"},
            {"label": "Weekly · all models", "percentUsed": 42, "resetsAt": "2026-12-24T12:00:00.000Z"},
            {"label": "Weekly · Opus", "percentUsed": 61.5, "resetsAt": "2026-12-24T12:00:00.000Z"},
        ],
    },
    "context": {"status": "ok", "tokensUsed": 194486, "contextWindow": 400000, "percentUsed": 49},
}


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "ROOMS_DIR", tmp_path / "rooms")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "chatroom.db")
    monkeypatch.setenv("CHATROOM_QUOTA_ENABLED", "1")
    monkeypatch.setenv("CHATROOM_AGY_BIN", "")
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", "")
    monkeypatch.setattr("server.codex_queue._queue", lambda *_a, **_kw: False)
    monkeypatch.setattr(quota, "_claude_now", lambda: _utc("2026-12-21T11:00:00Z"))
    quota.clear_caches()
    with TestClient(create_app()) as tc:
        yield tc
    quota.clear_caches()


def _transcript(path: Path, rows: list) -> str:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def _reply(model: str, inp: int, created: int, read: int, sidechain: bool = False) -> dict:
    usage = {"input_tokens": inp, "cache_creation_input_tokens": created, "cache_read_input_tokens": read,
             "output_tokens": 99}
    return {"type": "assistant", "isSidechain": sidechain, "message": {"model": model, "usage": usage}}


def test_hook_reads_last_main_thread_reply_and_never_guesses_the_window(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CHATROOM_CLAUDE_CONTEXT_LIMIT", raising=False)
    path = _transcript(tmp_path / "t.jsonl", [
        _reply("claude-opus-5-5", 5, 100, 1000),
        {"type": "user", "message": {"content": "secret prompt text"}},
        _reply("claude-haiku-5-5", 1, 1, 1, sidechain=True),   # subagent: skipped
        _reply("<synthetic>", 0, 0, 0),                         # no real usage: skipped
    ])
    assert chatroom_hook.context_fields({"transcript_path": path}) == {
        "context_used_tokens": 1105, "context_model": "claude-opus-5-5"}
    monkeypatch.setenv("CHATROOM_CLAUDE_CONTEXT_LIMIT", "400000")
    assert chatroom_hook.context_fields({"transcript_path": path})["context_limit_tokens"] == 400000
    assert chatroom_hook.context_fields({"transcript_path": str(tmp_path / "missing.jsonl")}) == {}
    assert chatroom_hook.context_fields({}) == {}


def test_hook_skips_a_partial_first_line_in_the_tail(tmp_path: Path, monkeypatch):
    big = {"type": "user", "message": {"content": "x" * 5000}}
    path = _transcript(tmp_path / "t.jsonl", [_reply("claude-opus-5-5", 1, 2, 3), big])
    monkeypatch.setattr(chatroom_hook, "TAIL_BYTES", (100, 1 << 20))  # first pass sees only part of `big`
    assert chatroom_hook.context_fields({"transcript_path": path})["context_used_tokens"] == 6


def test_report_usage_maps_the_app_usage_result():
    q = report_usage.quota_payload(USAGE)
    assert q["plan"] == "Pro" and q["source"] == "claude_app"
    assert [(b["window"], b.get("label")) for b in q["buckets"]] == [
        ("5h", None), ("weekly", None), ("weekly", "每周额度 · Opus")]
    assert q["buckets"][0]["used_pct"] == 48.0
    assert report_usage.context_payload(USAGE, "busy") == {
        "status": "busy", "heartbeat": True, "context_used_tokens": 194486, "context_limit_tokens": 400000}
    assert report_usage.quota_payload({"plan": {"status": "not_applicable"}}) is None
    assert report_usage.context_payload({"context": {"status": "unavailable"}}, "busy") is None


def test_claude_provider_round_trip_and_persistence(client: TestClient):
    providers = {p["platform"]: p for p in client.get("/api/quota").json()["providers"]}
    assert providers["claude"]["available"] is False
    assert providers["claude"]["error"] == "尚未收到 Claude 额度上报"

    r = client.post("/api/quota/claude", json=report_usage.quota_payload(USAGE))
    assert r.status_code == 200, r.text
    claude = r.json()
    assert claude["available"] is True and claude["plan_type"] == "Pro"
    buckets = claude["groups"][0]["buckets"]
    assert [(b["window"], b["label"], b["remaining_pct"]) for b in buckets] == [
        ("5h", "5 小时额度", 52.0), ("weekly", "每周额度", 58.0), ("weekly", "每周额度 · Opus", 38.5)]
    assert buckets[0]["reset_time"] == "2026-12-21T12:10:00Z"
    assert [b["id"] for b in buckets] == ["claude-5h", "claude-weekly", "claude-weekly-opus"]
    assert not any(b.get("estimated") for b in buckets)

    # served on the cached snapshot too, without waiting for the probe TTL, and kept across restarts
    snap = client.get("/api/quota").json()
    assert snap["providers"][-1]["groups"][0]["buckets"] == buckets
    assert json.loads((config.DATA_DIR / quota.CLAUDE_QUOTA_FILE).read_text())["plan"] == "Pro"


def test_claude_report_validation(client: TestClient):
    assert client.post("/api/quota/claude", json={"buckets": [{"window": "5h", "used_pct": -1}]}).status_code == 422
    assert client.post("/api/quota/claude", json={"buckets": "nope"}).status_code == 422
    over = client.post("/api/quota/claude", json={"buckets": [{"window": "5h", "used_pct": 130}]}).json()
    assert over["groups"][0]["buckets"][0]["remaining_pct"] == 0.0


def test_context_window_report_survives_used_only_updates(client: TestClient):
    assert client.post("/api/rooms/General/join",
                       json={"conv_id": "local_ctx", "handle": "Opus", "platform": "claude"}).status_code == 200
    s = client.post("/api/agents/local_ctx/status", json=report_usage.context_payload(USAGE, "busy")).json()
    assert s["token_usage"]["limit_tokens"] == 400000
    # the hook later sends used tokens only: the reported window stays and the percentage follows
    s = client.post("/api/agents/local_ctx/status", json={"status": "idle", "context_used_tokens": 300000,
                                                         "context_model": "claude-opus-5-5"}).json()
    assert s["token_usage"]["limit_tokens"] == 400000
    assert s["token_usage"]["remaining_pct"] == 25.0


def test_windows_roll_over_once_their_reset_time_passes(client: TestClient, monkeypatch):
    client.post("/api/quota/claude", json=report_usage.quota_payload(USAGE))

    # 5h reset (12:10) passed, weekly (24th 12:00) not yet: the 5h window is empty again, next reset unknown
    monkeypatch.setattr(quota, "_claude_now", lambda: _utc("2026-12-21T13:03:00Z"))
    b5, weekly, opus = client.get("/api/quota").json()["providers"][-1]["groups"][0]["buckets"]
    assert (b5["remaining_pct"], b5["reset_time"], b5["estimated"]) == (100.0, None, True)
    assert (weekly["remaining_pct"], weekly["reset_time"]) == (58.0, "2026-12-24T12:00:00Z")
    assert "estimated" not in weekly

    # ten days on, the weekly windows move to their next weekly slot
    monkeypatch.setattr(quota, "_claude_now", lambda: _utc("2027-01-03T09:00:00Z"))
    _, weekly, opus = client.get("/api/quota").json()["providers"][-1]["groups"][0]["buckets"]
    assert (weekly["remaining_pct"], weekly["reset_time"], weekly["estimated"]) == (100.0, "2027-01-07T12:00:00Z", True)
    assert opus["reset_time"] == "2027-01-07T12:00:00Z"

    # the stored report itself is untouched; a fresh report replaces the estimate
    assert json.loads((config.DATA_DIR / quota.CLAUDE_QUOTA_FILE).read_text())["buckets"][0]["remaining_pct"] == 52.0


def test_a_mod_report_keeps_the_plan_name(client: TestClient):
    client.post("/api/quota/claude", json=report_usage.quota_payload(USAGE))
    mod = client.post("/api/quota/claude", json={
        "source": "claude_mod", "buckets": [{"window": "5h", "used_pct": 20, "reset_time": "2026-12-21T12:10:00Z"}]}).json()
    assert mod["plan_type"] == "Pro" and mod["source"] == "claude_mod"
    assert mod["groups"][0]["buckets"][0]["remaining_pct"] == 80.0


# --- the crosstalk-quota mod: status and install, with the claude CLI faked ---------------------------

class _FakeClaude:
    def __init__(self, installed: bool = False, enabled: bool = True):
        self.items = [{"id": "other@x", "enabled": True}]
        if installed:
            self.items.append({"id": "crosstalk-quota@crosstalk", "enabled": enabled})
        self.calls: list[list[str]] = []

    def __call__(self, cli, args, timeout):
        import subprocess
        self.calls.append(list(args))
        if args[:2] == ["plugin", "list"]:
            return subprocess.CompletedProcess(args, 0, json.dumps(self.items), "")
        if args[:2] == ["plugin", "install"]:
            self.items.append({"id": "crosstalk-quota@crosstalk", "enabled": True})
            return subprocess.CompletedProcess(args, 0, '{"ok":true}', "")
        if args[:2] == ["plugin", "enable"]:
            for it in self.items:
                if it["id"] == "crosstalk-quota@crosstalk":
                    it["enabled"] = True
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 1, "", "unknown")


def _fake_cli(monkeypatch, fake: _FakeClaude):
    from server import claude_mod
    monkeypatch.setattr(claude_mod, "find_claude", lambda: "/fake/claude")
    monkeypatch.setattr(claude_mod, "_run", fake)
    return claude_mod


def test_mod_install_runs_the_fixed_command_once(client: TestClient, monkeypatch):
    fake = _FakeClaude()
    claude_mod = _fake_cli(monkeypatch, fake)

    st = client.get("/api/quota/claude/mod").json()
    assert (st["installed"], st["error"], st["plugin"]) == (False, None, "crosstalk-quota@crosstalk")
    assert st["install_command"].startswith("claude plugin install crosstalk-quota --marketplace ")

    # a cross-site form (no JSON body) cannot trigger it
    assert client.post("/api/quota/claude/mod/install").status_code == 422
    assert client.post("/api/quota/claude/mod/install", data={"confirm": "true"}).status_code == 422

    done = client.post("/api/quota/claude/mod/install", json={"confirm": True}).json()
    assert (done["installed"], done["enabled"], done["error"]) == (True, True, None)
    installs = [c for c in fake.calls if c[:2] == ["plugin", "install"]]
    assert installs == [["plugin", "install", "crosstalk-quota", "--marketplace", str(claude_mod.MOD_DIR),
                         "--scope", "user", "--json"]]

    # pressing it again changes nothing
    client.post("/api/quota/claude/mod/install", json={"confirm": True})
    assert len([c for c in fake.calls if c[:2] == ["plugin", "install"]]) == 1


def test_mod_install_re_enables_a_disabled_mod(client: TestClient, monkeypatch):
    fake = _FakeClaude(installed=True, enabled=False)
    _fake_cli(monkeypatch, fake)
    done = client.post("/api/quota/claude/mod/install", json={"confirm": True}).json()
    assert (done["installed"], done["enabled"]) == (True, True)
    assert ["plugin", "enable", "crosstalk-quota@crosstalk", "--scope", "user"] in fake.calls


def test_mod_status_without_a_cli_offers_the_command(client: TestClient, monkeypatch):
    from server import claude_mod
    monkeypatch.setattr(claude_mod, "find_claude", lambda: None)
    st = client.get("/api/quota/claude/mod").json()
    assert st["installed"] is False and st["error"] == "找不到 claude CLI"
    assert "crosstalk-quota" in st["install_command"]


def test_mod_status_skips_cli_probe_when_quota_disabled(client: TestClient, monkeypatch):
    from server import claude_mod

    called = False

    def _boom():
        nonlocal called
        called = True
        return "/fake/claude"

    monkeypatch.setenv("CHATROOM_QUOTA_ENABLED", "0")
    monkeypatch.setattr(claude_mod, "find_claude", _boom)
    st = client.get("/api/quota/claude/mod").json()
    assert called is False
    assert (st["installed"], st["enabled"], st["cli"], st["error"]) == (False, False, None, None)
