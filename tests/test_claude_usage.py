"""Claude context and plan-limit reporting (written by @ClaudeMod, 2026-12-21)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import config, quota
from server.app import create_app

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "hooks" / "claude"))
import chatroom_hook  # noqa: E402
import report_usage  # noqa: E402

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
    assert len({b["id"] for b in buckets}) == 3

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
