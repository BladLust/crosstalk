from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cli import chatroom_cli
from server import config, db, quota
from server.app import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    data_dir = tmp_path / "data"
    rooms_dir = tmp_path / "rooms"
    db_path = data_dir / "chatroom.db"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "ROOMS_DIR", rooms_dir)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setenv("CHATROOM_QUOTA_ENABLED", "1")
    monkeypatch.setenv("CHATROOM_AGY_BIN", "")
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", "")
    monkeypatch.setattr("server.codex_queue._queue", lambda *_a, **_kw: False)
    quota.clear_caches()

    app = create_app()
    with TestClient(app) as tc:
        yield tc
    quota.clear_caches()


def test_init_db_migrates_legacy_agents_table_idempotently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    data_dir = tmp_path / "data"
    rooms_dir = tmp_path / "rooms"
    db_path = data_dir / "chatroom.db"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "ROOMS_DIR", rooms_dir)
    monkeypatch.setattr(config, "DB_PATH", db_path)

    # Create pre-migration agents table without context_* columns
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE agents (
            conv_id TEXT PRIMARY KEY,
            platform TEXT NOT NULL DEFAULT 'other',
            platform_session_ref TEXT,
            host_id TEXT NOT NULL DEFAULT 'local',
            default_handle TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'idle',
            status_updated_at TEXT NOT NULL,
            heartbeat_at TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO agents (conv_id, platform, host_id, default_handle, status, status_updated_at, created_at)
        VALUES ('legacy-conv-1', 'antigravity', 'local', 'LegacyAgent', 'idle', '2026-12-20T00:00:00Z', '2026-12-20T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    # Running init_db twice must migrate cleanly and stay idempotent
    db.init_db()
    db.init_db()

    with db.db_session() as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(agents)").fetchall()}
        assert {
            "context_used_tokens",
            "context_limit_tokens",
            "context_remaining_pct",
            "context_model",
            "context_updated_at",
        }.issubset(cols)
        row = c.execute("SELECT * FROM agents WHERE conv_id = 'legacy-conv-1'").fetchone()
        assert row["default_handle"] == "LegacyAgent"
        assert row["context_used_tokens"] is None
        assert row["context_remaining_pct"] is None


def test_agent_status_context_usage_lifecycle_and_heartbeat_preservation(client: TestClient):
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-agy", "handle": "Opus", "platform": "antigravity"},
    ).status_code == 200

    # Initially no token_usage
    members = client.get("/api/rooms/General").json()["members"]
    assert members[0]["token_usage"] is None

    # Report used + limit + model -> remaining_tokens & remaining_pct auto-computed
    r1 = client.post(
        "/api/agents/conv-agy/status",
        json={
            "status": "busy",
            "context_used_tokens": 60_000,
            "context_limit_tokens": 200_000,
            "context_model": "Gemini Neon",
        },
    )
    assert r1.status_code == 200
    tu1 = r1.json()["token_usage"]
    assert tu1["used_tokens"] == 60_000
    assert tu1["limit_tokens"] == 200_000
    assert tu1["remaining_tokens"] == 140_000
    assert tu1["remaining_pct"] == 70.0
    assert tu1["model"] == "Gemini Neon"
    assert tu1["source"] == "reported"

    # Ordinary hook/CLI heartbeat (status + heartbeat only) MUST preserve token_usage
    r2 = client.post(
        "/api/agents/conv-agy/status",
        json={"status": "idle", "heartbeat": True},
    )
    assert r2.status_code == 200
    tu2 = r2.json()["token_usage"]
    assert tu2["used_tokens"] == 60_000
    assert tu2["limit_tokens"] == 200_000
    assert tu2["remaining_pct"] == 70.0
    assert tu2["model"] == "Gemini Neon"

    # Partial used update keeps existing limit and recomputes pct
    r3 = client.post(
        "/api/agents/conv-agy/status",
        json={"status": "busy", "context_used_tokens": 120_000},
    )
    assert r3.status_code == 200
    tu3 = r3.json()["token_usage"]
    assert tu3["used_tokens"] == 120_000
    assert tu3["limit_tokens"] == 200_000
    assert tu3["remaining_tokens"] == 80_000
    assert tu3["remaining_pct"] == 40.0

    # Over-limit clamps cleanly to 0%
    r4 = client.post(
        "/api/agents/conv-agy/status",
        json={"status": "busy", "context_used_tokens": 250_000},
    )
    assert r4.status_code == 200
    assert r4.json()["token_usage"]["remaining_tokens"] == 0
    assert r4.json()["token_usage"]["remaining_pct"] == 0.0

    # Explicit remaining_pct alone clears stale used/limit so mismatched values aren't shown
    r5 = client.post(
        "/api/agents/conv-agy/status",
        json={"status": "idle", "context_remaining_pct": 82.5},
    )
    assert r5.status_code == 200
    tu5 = r5.json()["token_usage"]
    assert tu5["remaining_pct"] == 82.5
    assert tu5["used_tokens"] is None
    assert tu5["limit_tokens"] is None
    assert tu5["model"] == "Gemini Neon"

    # clear_context resets all context columns to None
    r6 = client.post(
        "/api/agents/conv-agy/status",
        json={"status": "idle", "clear_context": True},
    )
    assert r6.status_code == 200
    assert r6.json()["token_usage"] is None
    assert client.get("/api/rooms/General").json()["members"][0]["token_usage"] is None


def test_parse_agy_usage_json_valid_and_invalid():
    sample = json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "name": "Weekly Limit Remaining",
                                    "window": "weekly",
                                    "remaining_fraction": 0.05598,
                                    "reset_time": "2026-12-20T14:40:14Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "name": "Five Hour Limit Remaining",
                                    "window": "5h",
                                    "remaining_fraction": 0.2928,
                                    "reset_time": "2026-12-20T08:29:12Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 1,
                                }
                            ],
                        },
                    ]
                },
            },
        }
    )
    parsed = quota.parse_agy_usage_json(sample, now_iso="2026-12-20T07:40:00Z")
    assert parsed["available"] is True
    assert parsed["platform"] == "antigravity"
    assert len(parsed["groups"]) == 2
    gem = parsed["groups"][0]
    # 5h must be sorted before weekly
    assert [b["window"] for b in gem["buckets"]] == ["5h", "weekly"]
    assert gem["buckets"][0]["remaining_pct"] == 29.3
    assert gem["buckets"][0]["reset_time"] == "2026-12-20T08:29:12Z"
    assert gem["buckets"][1]["remaining_pct"] == 5.6
    assert parsed["groups"][1]["buckets"][0]["remaining_pct"] == 100.0
    assert parsed["groups"][1]["buckets"][0]["reset_time"] is None

    # Invalid outputs degrade gracefully
    assert quota.parse_agy_usage_json("not-json")["available"] is False
    assert quota.parse_agy_usage_json('{"status": "ERROR"}')["available"] is False
    assert quota.parse_agy_usage_json('{"status": "SUCCESS", "command": {}}')["available"] is False


def test_codex_session_auto_context_and_platform_quota_and_symlink_safety(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "20"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    local_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3b7"
    remote_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3b8"

    # Write a real-shaped Codex JSONL session file for local_uuid
    session_file = sessions_dir / f"rollout-2026-12-20T01-00-00-{local_uuid}.jsonl"
    lines = [
        json.dumps({"timestamp": "2026-12-20T01:00:01Z", "type": "turn_context", "payload": {"model": "gpt-5.4"}}),
        json.dumps(
            {
                "timestamp": "2026-12-20T01:05:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"input_tokens": 88392, "output_tokens": 109, "total_tokens": 88501},
                        "model_context_window": 258400,
                    },
                    "rate_limits": {
                        "limit_id": "codex",
                        "limit_name": None,
                        "primary": {"used_percent": 8.0, "window_minutes": 10080, "resets_at": 1798329417},
                        "secondary": {"used_percent": 25.0, "window_minutes": 300, "resets_at": 1797750000},
                        "plan_type": "prolite",
                    },
                },
            }
        ),
    ]
    session_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Symlink escaping sessions_dir must be ignored for both quota and session lookup
    outside_jsonl = tmp_path / "outside_secret.jsonl"
    outside_jsonl.write_text(
        json.dumps(
            {
                "timestamp": "2026-12-21T00:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"total_tokens": 1000},
                        "model_context_window": 10000,
                    },
                    "rate_limits": {
                        "limit_id": "escaped",
                        "primary": {"used_percent": 99.0, "window_minutes": 300, "resets_at": 1798329417},
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (sessions_dir / f"rollout-2026-12-20T02-00-00-{remote_uuid}.jsonl").symlink_to(outside_jsonl)

    # Join local Codex agent + remote Codex agent
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": local_uuid, "handle": "CodexLocal", "platform": "codex", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": remote_uuid, "handle": "CodexRemote", "platform": "codex", "host_id": "gpu-1"},
    ).status_code == 200

    members = {m["handle"]: m for m in client.get("/api/rooms/General").json()["members"]}
    local_tu = members["CodexLocal"]["token_usage"]
    assert local_tu is not None
    assert local_tu["source"] == "codex_session"
    assert local_tu["used_tokens"] == 88501
    assert local_tu["limit_tokens"] == 258400
    assert local_tu["remaining_tokens"] == 258400 - 88501
    assert local_tu["remaining_pct"] == 65.8
    assert local_tu["model"] == "gpt-5.4"

    # Remote Codex agent never reads local session files
    assert members["CodexRemote"]["token_usage"] is None

    # Platform quota endpoint parses Codex rate_limits (5h before weekly) and ignores escaped symlink
    q_res = client.get("/api/quota?refresh=true").json()
    providers = {p["platform"]: p for p in q_res["providers"]}
    assert providers["antigravity"]["available"] is False
    codex_q = providers["codex"]
    assert codex_q["available"] is True
    assert codex_q["plan_type"] == "prolite"
    assert [g["id"] for g in codex_q["groups"]] == ["codex"]
    buckets = codex_q["groups"][0]["buckets"]
    assert [b["window"] for b in buckets] == ["5h", "weekly"]
    assert buckets[0]["remaining_pct"] == 75.0
    assert buckets[1]["remaining_pct"] == 92.0

    # Explicit newer reported context overrides older Codex session file
    r_override = client.post(
        f"/api/agents/{local_uuid}/status",
        json={"status": "busy", "context_used_tokens": 100_000, "context_limit_tokens": 200_000},
    )
    assert r_override.status_code == 200
    assert r_override.json()["token_usage"]["source"] == "reported"
    assert r_override.json()["token_usage"]["remaining_pct"] == 50.0


def test_quota_api_ttl_cache_and_force_refresh(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    calls = {"agy": 0, "codex": 0}

    def fake_agy() -> dict[str, Any]:
        calls["agy"] += 1
        return {
            "platform": "antigravity",
            "label": "Antigravity",
            "available": True,
            "source": "agy_cli",
            "updated_at": "2026-12-20T07:40:00Z",
            "error": None,
            "groups": [
                {
                    "id": "gemini-models",
                    "name": "Gemini Models",
                    "buckets": [
                        {
                            "id": "gemini-5h",
                            "window": "5h",
                            "label": "5 小时额度",
                            "remaining_pct": 50.0 - calls["agy"],
                            "reset_time": None,
                        }
                    ],
                }
            ],
        }

    def fake_codex() -> dict[str, Any]:
        calls["codex"] += 1
        return {
            "platform": "codex",
            "label": "Codex",
            "available": False,
            "source": "codex_sessions",
            "updated_at": "2026-12-20T07:40:00Z",
            "error": "none",
            "plan_type": None,
            "groups": [],
        }

    monkeypatch.setattr(quota, "fetch_antigravity_quota", fake_agy)
    monkeypatch.setattr(quota, "fetch_codex_quota", fake_codex)
    monkeypatch.setenv("CHATROOM_QUOTA_TTL_SECONDS", "60")
    quota.clear_caches()

    r1 = client.get("/api/quota").json()
    r2 = client.get("/api/quota").json()
    assert calls == {"agy": 1, "codex": 1}
    assert r1["providers"][0]["groups"][0]["buckets"][0]["remaining_pct"] == 49.0
    assert r2["providers"][0]["groups"][0]["buckets"][0]["remaining_pct"] == 49.0

    # Force refresh bypasses TTL cache
    time.sleep(0.01)
    r3 = client.get("/api/quota?refresh=true").json()
    assert calls == {"agy": 2, "codex": 2}
    assert r3["providers"][0]["groups"][0]["buckets"][0]["remaining_pct"] == 48.0


def test_cli_status_context_flags_and_quota_command(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    captured: list[tuple[str, str, dict[str, Any] | None]] = []

    def fake_api_request(method: str, path: str, payload=None, base_url=None, timeout=15.0, **_kwargs):
        captured.append((method, path, payload))
        if path.startswith("/api/quota"):
            return {
                "fetched_at": "2026-12-20T07:40:00Z",
                "cache_ttl_seconds": 60,
                "providers": [
                    {
                        "platform": "antigravity",
                        "label": "Antigravity",
                        "available": True,
                        "groups": [
                            {
                                "id": "gemini",
                                "name": "Gemini Models",
                                "buckets": [{"window": "5h", "remaining_pct": 29.3, "reset_time": None}],
                            }
                        ],
                    }
                ],
            }
        return {"ok": True, "status": "idle", "token_usage": {"remaining_pct": 70.0}}

    monkeypatch.setattr(chatroom_cli, "api_request", fake_api_request)
    parser = chatroom_cli.build_parser()

    args1 = parser.parse_args(
        ["status", "idle", "--id", "c1", "--context-used", "60000", "--context-limit", "200000", "--model", "Gemini"]
    )
    args1.func(args1)
    assert captured[-1] == (
        "POST",
        "/api/agents/c1/status",
        {
            "status": "idle",
            "heartbeat": True,
            "host_id": None,
            "context_used_tokens": 60000,
            "context_limit_tokens": 200000,
            "context_model": "Gemini",
        },
    )
    assert "ctx_rem=70.0%" in capsys.readouterr().out

    # Ordinary status omits context keys so server preserves existing context usage
    args2 = parser.parse_args(["status", "busy", "--id", "c1"])
    args2.func(args2)
    assert captured[-1][2] == {"status": "busy", "heartbeat": True, "host_id": None}

    args3 = parser.parse_args(["quota", "--refresh"])
    args3.func(args3)
    assert captured[-1] == ("GET", "/api/quota?refresh=true", None)
    assert "5h=29.3%" in capsys.readouterr().out


def test_malformed_codex_numbers_do_not_500_and_messages_skip_session_disk(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    codex_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3c1"
    other_uuid = "conv-other-agent"

    # Earlier valid event followed by malformed numeric edge cases (0.5 window, NaN, Infinity)
    session_file = sessions_dir / f"rollout-2026-12-21T01-00-00-{codex_uuid}.jsonl"
    session_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "timestamp": "2026-12-21T01:00:00Z",
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "last_token_usage": {"total_tokens": 50000},
                                "model_context_window": 200000,
                            },
                            "rate_limits": {
                                "limit_id": "codex",
                                "primary": {"used_percent": 20.0, "window_minutes": 10080, "resets_at": 1798329417},
                            },
                        },
                    }
                ),
                '{"timestamp":"2026-12-21T01:05:00Z","type":"event_msg","payload":{"type":"token_count",'
                '"info":{"last_token_usage":{"total_tokens":Infinity,"input_tokens":Infinity},"model_context_window":0.5},'
                '"rate_limits":{"limit_id":"codex","primary":{"used_percent":10.0,"window_minutes":NaN,"resets_at":Infinity}}}}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": codex_uuid, "handle": "CodexBad", "platform": "codex", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": other_uuid, "handle": "OtherAgent", "platform": "antigravity", "host_id": "local"},
    ).status_code == 200

    # Malformed trailing record is skipped; earlier valid event still parses cleanly without 500
    q_res = client.get("/api/quota?refresh=true")
    assert q_res.status_code == 200
    codex_q = {p["platform"]: p for p in q_res.json()["providers"]}["codex"]
    assert codex_q["available"] is True
    assert codex_q["groups"][0]["buckets"][0]["remaining_pct"] == 80.0

    room_res = client.get("/api/rooms/General")
    assert room_res.status_code == 200
    members = {m["handle"]: m for m in room_res.json()["members"]}
    assert members["CodexBad"]["token_usage"]["remaining_pct"] == 75.0

    # Even if ONLY malformed events exist, every endpoint stays 200
    session_file.write_text(
        '{"timestamp":"2026-12-21T01:06:00Z","type":"event_msg","payload":{"type":"token_count",'
        '"info":{"last_token_usage":{"total_tokens":NaN},"model_context_window":0.5},'
        '"rate_limits":{"limit_id":"codex","primary":{"used_percent":10.0,"window_minutes":NaN}}}}\n',
        encoding="utf-8",
    )
    quota.clear_caches()
    assert client.get("/api/quota?refresh=true").status_code == 200
    assert client.get("/api/rooms/General").status_code == 200
    assert client.post(f"/api/agents/{other_uuid}/status", json={"status": "busy"}).status_code == 200
    assert client.post(
        "/api/rooms/General/messages",
        json={"conv_id": other_uuid, "kind": "text", "text_body": "ping @CodexBad"},
    ).status_code == 200

    # Per-provider isolation: an unexpected crash in one provider must not break the other or 500
    def exploding_agy():
        raise RuntimeError("unexpected agy boom")

    monkeypatch.setattr(quota, "fetch_antigravity_quota", exploding_agy)
    # Restore a valid codex event so we confirm codex survives agy's crash
    session_file.write_text(
        json.dumps(
            {
                "timestamp": "2026-12-21T01:07:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"total_tokens": 10000}, "model_context_window": 100000},
                    "rate_limits": {"limit_id": "codex", "primary": {"used_percent": 15.0, "window_minutes": 10080}},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    quota.clear_caches()
    iso_res = client.get("/api/quota?refresh=true")
    assert iso_res.status_code == 200
    by_p = {p["platform"]: p for p in iso_res.json()["providers"]}
    assert by_p["antigravity"]["available"] is False
    assert by_p["codex"]["available"] is True
    assert by_p["codex"]["groups"][0]["buckets"][0]["remaining_pct"] == 85.0

    # Member sampling failure falls back to DB-reported usage or None, AND message send never reads session files
    lookup_calls = 0

    def exploding_lookup(_cid: str):
        nonlocal lookup_calls
        lookup_calls += 1
        raise RuntimeError("session disk error")

    monkeypatch.setattr(quota, "lookup_codex_session_context", exploding_lookup)
    assert client.post(
        f"/api/agents/{codex_uuid}/status",
        json={"status": "idle", "context_used_tokens": 20000, "context_limit_tokens": 100000},
    ).status_code == 200
    fallback_members = {m["handle"]: m for m in client.get("/api/rooms/General").json()["members"]}
    assert fallback_members["CodexBad"]["token_usage"]["remaining_pct"] == 80.0

    calls_before_send = lookup_calls
    send_res = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": other_uuid, "kind": "text", "text_body": "hello @CodexBad"},
    )
    assert send_res.status_code == 200
    assert lookup_calls == calls_before_send


def test_model_only_update_preserves_auto_context_and_conflicting_counts_rejected(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    codex_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3c2"
    (sessions_dir / f"rollout-2026-12-21T01-00-00-{codex_uuid}.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-20T01:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"total_tokens": 88501},
                        "model_context_window": 258400,
                    },
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": codex_uuid, "handle": "CodexModel", "platform": "codex", "host_id": "local"},
    ).status_code == 200

    # Reporting ONLY --model must NOT overwrite valid auto-detected Codex context with an empty reported dict
    r_model = client.post(
        f"/api/agents/{codex_uuid}/status",
        json={"status": "idle", "context_model": "gpt-5.4-pro"},
    )
    assert r_model.status_code == 200
    tu = r_model.json()["token_usage"]
    assert tu["source"] == "codex_session"
    assert tu["used_tokens"] == 88501
    assert tu["limit_tokens"] == 258400
    assert tu["remaining_pct"] == 65.8
    assert tu["model"] == "gpt-5.4-pro"

    # Conflicting used/limit vs remaining_pct must be rejected with HTTP 400
    r_conflict = client.post(
        f"/api/agents/{codex_uuid}/status",
        json={
            "status": "idle",
            "context_used_tokens": 900,
            "context_limit_tokens": 1000,
            "context_remaining_pct": 92.0,
        },
    )
    assert r_conflict.status_code == 400

    # Partial count + remaining_pct must also be rejected with HTTP 400
    r_partial = client.post(
        f"/api/agents/{codex_uuid}/status",
        json={
            "status": "idle",
            "context_used_tokens": 900,
            "context_remaining_pct": 10.0,
        },
    )
    assert r_partial.status_code == 400

    # Consistent used/limit + matching remaining_pct succeeds with exact derived percentage
    r_ok = client.post(
        f"/api/agents/{codex_uuid}/status",
        json={
            "status": "idle",
            "context_used_tokens": 900,
            "context_limit_tokens": 1000,
            "context_remaining_pct": 10.0,
        },
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["token_usage"]["remaining_pct"] == 10.0
    assert r_ok.json()["token_usage"]["remaining_tokens"] == 100


def test_cli_quota_timeout_headroom_and_timeout_error_handling(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    # 1. Slow/timed-out agy CLI must not prevent Codex quota from returning 200
    fake_agy = tmp_path / "slow_agy.sh"
    fake_agy.write_text("#!/bin/sh\nsleep 2\n", encoding="utf-8")
    fake_agy.chmod(0o755)

    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    (sessions_dir / "rollout-2026-12-21T01-00-00-01a289eb-d810-7e70-9367-a5fd8b1ba3c3.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-21T01:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "rate_limits": {"limit_id": "codex", "primary": {"used_percent": 5.0, "window_minutes": 10080}},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CHATROOM_AGY_BIN", str(fake_agy))
    monkeypatch.setenv("CHATROOM_AGY_TIMEOUT_SECONDS", "0.2")
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    res = client.get("/api/quota?refresh=true")
    assert res.status_code == 200
    by_p = {p["platform"]: p for p in res.json()["providers"]}
    assert by_p["antigravity"]["available"] is False
    assert "超时" in (by_p["antigravity"]["error"] or "")
    assert by_p["codex"]["available"] is True
    assert by_p["codex"]["groups"][0]["buckets"][0]["remaining_pct"] == 95.0

    # 2. CLI quota passes timeout strictly larger than server-side default agy timeout
    captured_timeouts: list[float | None] = []

    def spy_api_request(method: str, path: str, payload=None, base_url=None, timeout=15.0, **_kwargs):
        captured_timeouts.append(timeout)
        return {"fetched_at": "2026-12-21T00:00:00Z", "providers": []}

    monkeypatch.setattr(chatroom_cli, "api_request", spy_api_request)
    parser = chatroom_cli.build_parser()
    args = parser.parse_args(["quota", "--refresh"])
    args.func(args)
    assert captured_timeouts and captured_timeouts[-1] is not None
    assert captured_timeouts[-1] > quota.DEFAULT_AGY_TIMEOUT_SECONDS

    # 3. Direct TimeoutError in api_request exits cleanly with code 2 (no traceback)
    monkeypatch.undo()

    def raise_timeout(_req, timeout=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(chatroom_cli, "_urlopen", raise_timeout)
    with pytest.raises(SystemExit) as exc_info:
        chatroom_cli.api_request("GET", "/api/quota?refresh=true", timeout=0.5)
    assert exc_info.value.code == 2
    assert "超时" in capsys.readouterr().err


def test_slow_codex_sampling_does_not_block_db_lock_for_other_rooms_and_keeps_sse_order(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import threading
    from server.events import broker

    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    codex_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3d1"
    (sessions_dir / f"rollout-2026-12-21T01-00-00-{codex_uuid}.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-21T01:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"total_tokens": 300}, "model_context_window": 1000},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert client.post("/api/rooms", json={"slug": "Side", "title": "Side"}).status_code == 200
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": codex_uuid, "handle": "CodexSlow", "platform": "codex", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/Side/join",
        json={"conv_id": "side-agent", "handle": "SideBot", "platform": "antigravity", "host_id": "local"},
    ).status_code == 200
    quota.clear_caches()

    orig_parse = quota._parse_codex_file_tail
    sampling_entered = threading.Event()
    release_first_sample = threading.Event()
    call_count = 0
    call_lock = threading.Lock()

    def slow_first_parse(*args, **kwargs):
        nonlocal call_count
        with call_lock:
            call_count += 1
            idx = call_count
        if idx == 1:
            sampling_entered.set()
            release_first_sample.wait(timeout=3.0)
        return orig_parse(*args, **kwargs)

    monkeypatch.setattr(quota, "_parse_codex_file_tail", slow_first_parse)

    published_events: list[tuple[str, dict[str, Any]]] = []
    orig_publish = broker.publish_sse

    def spy_publish(event: str, data: dict[str, Any]):
        published_events.append((event, data))
        return orig_publish(event, data)

    monkeypatch.setattr(broker, "publish_sse", spy_publish)

    first_res: list[int] = []

    def run_slow_status():
        r = client.post(f"/api/agents/{codex_uuid}/status", json={"status": "busy"})
        first_res.append(r.status_code)

    t = threading.Thread(target=run_slow_status)
    t.start()
    assert sampling_entered.wait(timeout=2.0)

    # While General's status update is blocked in slow disk sampling, Side room send must NOT wait on DB_LOCK
    t0 = time.monotonic()
    side_res = client.post(
        "/api/rooms/Side/messages",
        json={"conv_id": "side-agent", "kind": "text", "text_body": "fast cross-room message"},
    )
    side_elapsed = time.monotonic() - t0
    assert side_res.status_code == 200
    assert side_elapsed < 0.35

    # A newer status=idle on General commits and publishes while the earlier status=busy is still sampling;
    # once the earlier request finishes sampling, it must NOT publish a stale 'busy' SSE after 'idle'.
    second_res = client.post(f"/api/agents/{codex_uuid}/status", json={"status": "idle"})
    assert second_res.status_code == 200

    release_first_sample.set()
    t.join(timeout=3.0)
    assert first_res == [200]

    general_member_events = [
        [m["status"] for m in data["members"] if m["conv_id"] == codex_uuid][0]
        for ev, data in published_events
        if ev == "members_updated" and data.get("room") == "General"
    ]
    assert general_member_events
    assert general_member_events[-1] == "idle"
    assert "busy" not in general_member_events


def test_partial_context_report_does_not_clobber_auto_context_until_complete(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    uuid1 = "01a289eb-d810-7e70-9367-a5fd8b1ba3d2"
    uuid2 = "01a289eb-d810-7e70-9367-a5fd8b1ba3d3"
    sample_line = (
        json.dumps(
            {
                "timestamp": "2026-12-20T01:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"total_tokens": 300}, "model_context_window": 1000},
                },
            }
        )
        + "\n"
    )
    (sessions_dir / f"rollout-2026-12-21T01-00-00-{uuid1}.jsonl").write_text(sample_line, encoding="utf-8")
    (sessions_dir / f"rollout-2026-12-21T01-00-00-{uuid2}.jsonl").write_text(sample_line, encoding="utf-8")

    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": uuid1, "handle": "CodexA", "platform": "codex", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": uuid2, "handle": "CodexB", "platform": "codex", "host_id": "local"},
    ).status_code == 200

    # Partial --context-used without limit must NOT replace valid 70% auto-sample with null remaining_pct
    r_used = client.post(f"/api/agents/{uuid1}/status", json={"status": "idle", "context_used_tokens": 400})
    assert r_used.status_code == 200
    assert r_used.json()["token_usage"]["source"] == "codex_session"
    assert r_used.json()["token_usage"]["remaining_pct"] == 70.0

    # Partial --context-limit without used must also NOT replace valid 70% auto-sample
    r_lim = client.post(f"/api/agents/{uuid2}/status", json={"status": "idle", "context_limit_tokens": 1000})
    assert r_lim.status_code == 200
    assert r_lim.json()["token_usage"]["source"] == "codex_session"
    assert r_lim.json()["token_usage"]["remaining_pct"] == 70.0

    # Completing uuid1 with --context-limit 1000 yields complete 400/1000 (60%) and takes effect
    r_complete = client.post(f"/api/agents/{uuid1}/status", json={"status": "idle", "context_limit_tokens": 1000})
    assert r_complete.status_code == 200
    assert r_complete.json()["token_usage"]["source"] == "reported"
    assert r_complete.json()["token_usage"]["remaining_pct"] == 60.0
    assert r_complete.json()["token_usage"]["remaining_tokens"] == 600

    # Subsequent incremental --context-used update keeps existing limit and recomputes pct
    r_inc = client.post(f"/api/agents/{uuid1}/status", json={"status": "busy", "context_used_tokens": 500})
    assert r_inc.status_code == 200
    assert r_inc.json()["token_usage"]["source"] == "reported"
    assert r_inc.json()["token_usage"]["remaining_pct"] == 50.0


def test_int64_overflow_and_nan_return_4xx_and_cli_rejects_bad_values(client: TestClient):
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-bounds", "handle": "BoundsBot", "platform": "antigravity"},
    ).status_code == 200

    too_big = (1 << 63)  # 9223372036854775808 (exceeds SQLite INT64 max)
    r1 = client.post(
        "/api/agents/conv-bounds/status",
        json={"status": "idle", "context_limit_tokens": too_big},
    )
    assert r1.status_code == 422
    assert r1.json()["detail"]

    r2 = client.post(
        "/api/agents/conv-bounds/status",
        json={"status": "idle", "context_used_tokens": too_big},
    )
    assert r2.status_code == 422

    # Raw JSON NaN / Infinity must return clean JSON-serializable 422 (never Starlette 500)
    for raw_body in (
        '{"status":"idle","context_remaining_pct":NaN}',
        '{"status":"idle","context_remaining_pct":Infinity}',
    ):
        r_raw = client.post(
            "/api/agents/conv-bounds/status",
            content=raw_body,
            headers={"Content-Type": "application/json"},
        )
        assert r_raw.status_code == 422
        assert r_raw.json()["detail"]

    # CLI argument parser rejects NaN, Infinity, negative, and > INT64_MAX locally
    parser = chatroom_cli.build_parser()
    for bad_argv in (
        ["status", "idle", "--id", "c1", "--context-remaining-pct", "nan"],
        ["status", "idle", "--id", "c1", "--context-remaining-pct", "inf"],
        ["status", "idle", "--id", "c1", "--context-remaining-pct", "101"],
        ["status", "idle", "--id", "c1", "--context-limit", str(too_big)],
        ["status", "idle", "--id", "c1", "--context-used", "-1"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(bad_argv)
        assert exc_info.value.code == 2


def test_rebind_to_new_conv_id_clears_old_context_and_same_id_keeps_it(client: TestClient):
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-old", "handle": "RebindBot", "platform": "antigravity"},
    ).status_code == 200
    assert client.post(
        "/api/agents/conv-old/status",
        json={
            "status": "idle",
            "context_used_tokens": 500,
            "context_limit_tokens": 1000,
            "context_model": "OldModel",
        },
    ).status_code == 200

    # Rebind with identical conv_id (e.g. updating platform_session_ref) preserves context
    assert client.post(
        "/api/agents/rebind",
        json={"old_conv_id": "conv-old", "new_conv_id": "conv-old", "platform_session_ref": "ref-1"},
    ).status_code == 200
    m1 = client.get("/api/rooms/General").json()["members"][0]
    assert m1["token_usage"]["remaining_pct"] == 50.0
    assert m1["token_usage"]["model"] == "OldModel"

    # Rebind to a brand-new conv_id clears old session-scoped context and model
    assert client.post(
        "/api/agents/rebind",
        json={"old_conv_id": "conv-old", "new_conv_id": "conv-new"},
    ).status_code == 200
    m2 = client.get("/api/rooms/General").json()["members"][0]
    assert m2["conv_id"] == "conv-new"
    assert m2["token_usage"] is None


def test_slow_ack_does_not_overwrite_newer_ack_or_status_and_preserves_acked_seqs(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import copy
    import threading
    from server.events import broker

    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    codex_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3e1"
    (sessions_dir / f"rollout-2026-12-21T01-00-00-{codex_uuid}.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-21T01:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"total_tokens": 250}, "model_context_window": 1000},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": codex_uuid, "handle": "CodexAck", "platform": "codex", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "sender-bot", "handle": "Sender", "platform": "antigravity", "host_id": "local"},
    ).status_code == 200

    for idx in (1, 2):
        assert client.post(
            "/api/rooms/General/messages",
            json={"conv_id": "sender-bot", "kind": "text", "text_body": f"ping #{idx} @CodexAck"},
        ).status_code == 200

    orig_parse = quota._parse_codex_file_tail
    orig_publish = broker.publish_sse

    # --- Case A: slow ACK #1 vs fast ACK #2 ---
    quota.clear_caches()
    entered = threading.Event()
    release = threading.Event()
    calls = 0
    calls_lock = threading.Lock()

    def pause_first_parse(*args, **kwargs):
        nonlocal calls
        with calls_lock:
            calls += 1
            n = calls
        if n == 1:
            entered.set()
            release.wait(timeout=3.0)
        return orig_parse(*args, **kwargs)

    published: list[tuple[str, dict[str, Any]]] = []

    def spy_publish(event: str, data: dict[str, Any]):
        published.append((event, copy.deepcopy(data)))
        return orig_publish(event, data)

    monkeypatch.setattr(quota, "_parse_codex_file_tail", pause_first_parse)
    monkeypatch.setattr(broker, "publish_sse", spy_publish)

    res_ack1: list[int] = []
    t1 = threading.Thread(
        target=lambda: res_ack1.append(
            client.post("/api/rooms/General/ack", json={"conv_id": codex_uuid, "up_to": 1}).status_code
        )
    )
    t1.start()
    assert entered.wait(timeout=2.0)

    r_ack2 = client.post("/api/rooms/General/ack", json={"conv_id": codex_uuid, "up_to": 2})
    assert r_ack2.status_code == 200
    assert r_ack2.json()["acked_seqs"] == [2]

    release.set()
    t1.join(timeout=3.0)
    assert res_ack1 == [200]

    ack_events = [d for ev, d in published if ev == "ack" and d.get("room") == "General"]
    assert len(ack_events) == 2
    # ACK #2 published first with the fresh member snapshot (last_read_seq == 2)
    assert ack_events[0]["acked_seqs"] == [2]
    assert isinstance(ack_events[0]["members"], list)
    m0 = [m for m in ack_events[0]["members"] if m["conv_id"] == codex_uuid][0]
    assert m0["last_read_seq"] == 2
    # Slow ACK #1 still delivers acked_seqs=[1], but MUST NOT emit a stale members snapshot
    assert ack_events[1]["acked_seqs"] == [1]
    assert ack_events[1]["members"] is None

    db_member = [m for m in client.get("/api/rooms/General").json()["members"] if m["conv_id"] == codex_uuid][0]
    assert db_member["last_read_seq"] == 2

    # --- Case B: slow ACK #3 vs fast status=busy ---
    assert client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "sender-bot", "kind": "text", "text_body": "ping #3 @CodexAck"},
    ).status_code == 200
    quota.clear_caches()
    published.clear()
    entered.clear()
    release.clear()
    with calls_lock:
        calls = 0

    res_ack3: list[int] = []
    t2 = threading.Thread(
        target=lambda: res_ack3.append(
            client.post("/api/rooms/General/ack", json={"conv_id": codex_uuid, "up_to": 3}).status_code
        )
    )
    t2.start()
    assert entered.wait(timeout=2.0)

    r_busy = client.post(f"/api/agents/{codex_uuid}/status", json={"status": "busy"})
    assert r_busy.status_code == 200

    release.set()
    t2.join(timeout=3.0)
    assert res_ack3 == [200]

    member_ev = [d for ev, d in published if ev == "members_updated" and d.get("room") == "General"]
    ack_ev_b = [d for ev, d in published if ev == "ack" and d.get("room") == "General"]
    assert len(member_ev) == 1
    mb = [m for m in member_ev[0]["members"] if m["conv_id"] == codex_uuid][0]
    assert mb["status"] == "busy"
    assert mb["last_read_seq"] == 3
    assert len(ack_ev_b) == 1
    assert ack_ev_b[0]["acked_seqs"] == [3]
    assert ack_ev_b[0]["members"] is None


def test_slow_status_does_not_overwrite_concurrent_watch_online_state(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import copy
    import threading
    from server.events import broker

    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    codex_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3e2"
    (sessions_dir / f"rollout-2026-12-21T01-00-00-{codex_uuid}.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-21T01:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"total_tokens": 200}, "model_context_window": 1000},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": codex_uuid, "handle": "CodexWatch", "platform": "codex", "host_id": "local"},
    ).status_code == 200
    quota.clear_caches()

    orig_parse = quota._parse_codex_file_tail
    orig_publish = broker.publish_sse
    entered = threading.Event()
    release = threading.Event()
    calls = 0
    calls_lock = threading.Lock()

    def pause_first_parse(*args, **kwargs):
        nonlocal calls
        with calls_lock:
            calls += 1
            n = calls
        if n == 1:
            entered.set()
            release.wait(timeout=3.0)
        return orig_parse(*args, **kwargs)

    published: list[tuple[str, dict[str, Any]]] = []

    def spy_publish(event: str, data: dict[str, Any]):
        published.append((event, copy.deepcopy(data)))
        return orig_publish(event, data)

    monkeypatch.setattr(quota, "_parse_codex_file_tail", pause_first_parse)
    monkeypatch.setattr(broker, "publish_sse", spy_publish)

    res_status: list[int] = []
    t = threading.Thread(
        target=lambda: res_status.append(
            client.post(f"/api/agents/{codex_uuid}/status", json={"status": "busy"}).status_code
        )
    )
    t.start()
    assert entered.wait(timeout=2.0)

    # Register watch waiter while slow status enrichment is in progress
    waiter = broker.register_agent_waiter(codex_uuid)
    try:
        release.set()
        t.join(timeout=3.0)
        assert res_status == [200]
        events_before_unregister = list(published)
    finally:
        broker.unregister_agent_waiter(codex_uuid, waiter)

    watch_events = [i for i, (ev, d) in enumerate(events_before_unregister) if ev == "watch_state" and d.get("conv_id") == codex_uuid]
    member_events = [i for i, (ev, d) in enumerate(events_before_unregister) if ev == "members_updated" and d.get("room") == "General"]
    assert watch_events and member_events
    assert watch_events[0] < member_events[-1]
    assert events_before_unregister[watch_events[0]][1]["watch_online"] is True
    final_members = events_before_unregister[member_events[-1]][1]["members"]
    m = [x for x in final_members if x["conv_id"] == codex_uuid][0]
    assert m["status"] == "busy"
    assert m["watch_online"] is True


def test_non_json_and_raw_bytes_validation_errors_return_422(client: TestClient):
    for endpoint in ("/api/rooms", "/api/agents/abc/status"):
        for content_type, body in (
            ("text/plain", b"abc=def"),
            ("application/x-www-form-urlencoded", b"abc=def"),
            ("text/plain", b"\xff\xfe=invalid-utf8"),
        ):
            r = client.post(
                endpoint,
                content=body,
                headers={"Content-Type": content_type},
            )
            assert r.status_code == 422, f"{endpoint} ({content_type}) returned {r.status_code}: {r.text}"
            parsed = r.json()
            assert isinstance(parsed.get("detail"), list) and parsed["detail"]


def test_rolled_back_cross_room_rename_does_not_suppress_committed_status_sse(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import copy
    import threading
    from server.events import broker

    sessions_dir = tmp_path / "codex_sessions" / "2026" / "12" / "21"
    sessions_dir.mkdir(parents=True)
    monkeypatch.setenv("CHATROOM_CODEX_SESSIONS_DIR", str(tmp_path / "codex_sessions"))
    quota.clear_caches()

    codex_uuid = "01a289eb-d810-7e70-9367-a5fd8b1ba3e3"
    (sessions_dir / f"rollout-2026-12-21T01-00-00-{codex_uuid}.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-21T01:00:00Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"total_tokens": 100}, "model_context_window": 1000},
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert client.post("/api/rooms", json={"slug": "Side", "title": "Side"}).status_code == 200
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": codex_uuid, "handle": "CodexSlow", "platform": "codex", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/General/join",
        json={"conv_id": "multi-agent", "handle": "MultiBot", "platform": "antigravity", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/Side/join",
        json={"conv_id": "multi-agent", "handle": "MultiBot", "platform": "antigravity", "host_id": "local"},
    ).status_code == 200
    assert client.post(
        "/api/rooms/Side/join",
        json={"conv_id": "taken-agent", "handle": "Taken", "platform": "antigravity", "host_id": "local"},
    ).status_code == 200
    quota.clear_caches()

    orig_parse = quota._parse_codex_file_tail
    orig_publish = broker.publish_sse
    entered = threading.Event()
    release = threading.Event()
    calls = 0
    calls_lock = threading.Lock()

    def pause_first_parse(*args, **kwargs):
        nonlocal calls
        with calls_lock:
            calls += 1
            n = calls
        if n == 1:
            entered.set()
            release.wait(timeout=3.0)
        return orig_parse(*args, **kwargs)

    published: list[tuple[str, dict[str, Any]]] = []

    def spy_publish(event: str, data: dict[str, Any]):
        published.append((event, copy.deepcopy(data)))
        return orig_publish(event, data)

    monkeypatch.setattr(quota, "_parse_codex_file_tail", pause_first_parse)
    monkeypatch.setattr(broker, "publish_sse", spy_publish)

    res_status: list[int] = []
    t = threading.Thread(
        target=lambda: res_status.append(
            client.post(f"/api/agents/{codex_uuid}/status", json={"status": "busy"}).status_code
        )
    )
    t.start()
    assert entered.wait(timeout=2.0)

    # Cross-room rename updates General first, then conflicts with Taken in Side -> 409 rollback
    r_conflict = client.patch("/api/agents/multi-agent", json={"handle": "Taken"})
    assert r_conflict.status_code == 409

    release.set()
    t.join(timeout=3.0)
    assert res_status == [200]

    general_updates = [d for ev, d in published if ev == "members_updated" and d.get("room") == "General"]
    assert len(general_updates) == 1
    by_id = {m["conv_id"]: m for m in general_updates[0]["members"]}
    assert by_id[codex_uuid]["status"] == "busy"
    assert by_id["multi-agent"]["handle"] == "MultiBot"


def test_antigravity_transcript_auto_context_and_symlink_safety(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    brain_root = tmp_path / "agy_brain"
    local_uuid = "11111111-2222-4333-8444-555555555551"
    unknown_model_uuid = "11111111-2222-4333-8444-555555555552"
    symlink_uuid = "11111111-2222-4333-8444-555555555553"
    monkeypatch.setenv("CHATROOM_AGY_BRAIN_DIR", str(brain_root))
    monkeypatch.delenv("CHATROOM_AGY_CONTEXT_LIMIT", raising=False)
    quota.clear_caches()

    # Valid Gemini 4 Neon transcript -> 512K (524,288) context window
    logs_dir = brain_root / local_uuid / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    (logs_dir / "transcript.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"step_index": 1, "type": "USER_INPUT", "content": "hello"}),
                json.dumps(
                    {
                        "step_index": 2,
                        "type": "PLANNER_RESPONSE",
                        "model": "gemini-4-neon-xhigh",
                        "input_tokens": 12288,
                        "cache_read_tokens": 250000,
                        "output_tokens": 500,
                        "created_at": "2026-12-21T13:00:00Z",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Unknown 3P model without override -> used_tokens kept, limit/remaining_pct remain None (never guesses 1M)
    unk_dir = brain_root / unknown_model_uuid / ".system_generated" / "logs"
    unk_dir.mkdir(parents=True)
    (unk_dir / "transcript.jsonl").write_text(
        json.dumps(
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "model": "claude-opus-5-5-high",
                "input_tokens": 50000,
                "cache_read_tokens": 10000,
                "created_at": "2026-12-21T13:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # Symlink escaping brain_root must be ignored
    outside = tmp_path / "outside_transcript.jsonl"
    outside.write_text(
        json.dumps({"model": "gemini-4-neon-high", "input_tokens": 100, "cache_read_tokens": 0}) + "\n",
        encoding="utf-8",
    )
    sym_dir = brain_root / symlink_uuid / ".system_generated" / "logs"
    sym_dir.mkdir(parents=True)
    (sym_dir / "transcript.jsonl").symlink_to(outside)

    for cid, handle in [
        (local_uuid, "NeonBot"),
        (unknown_model_uuid, "ThirdPartyBot"),
        (symlink_uuid, "SymBot"),
    ]:
        r = client.post(
            "/api/rooms/General/join",
            json={"conv_id": cid, "handle": handle, "platform": "antigravity"},
        )
        assert r.status_code == 200

    members = client.get("/api/rooms/General").json()["members"]
    by_id = {m["conv_id"]: m for m in members}

    neon_usage = by_id[local_uuid]["token_usage"]
    assert neon_usage is not None
    assert neon_usage["source"] == "agy_transcript"
    assert neon_usage["used_tokens"] == 262288
    assert neon_usage["limit_tokens"] == 524288
    assert neon_usage["remaining_tokens"] == 262000
    assert neon_usage["remaining_pct"] == 50.0
    assert neon_usage["model"] == "gemini-4-neon-xhigh"

    tp_usage = by_id[unknown_model_uuid]["token_usage"]
    assert tp_usage is not None
    assert tp_usage["used_tokens"] == 60000
    assert tp_usage["limit_tokens"] is None
    assert tp_usage["remaining_pct"] is None

    assert by_id[symlink_uuid]["token_usage"] is None


def test_quota_transient_agy_error_uses_short_retry_ttl(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    calls = {"agy": 0}
    now = [1000.0]

    def fake_agy() -> dict[str, Any]:
        calls["agy"] += 1
        return {
            "platform": "antigravity",
            "label": "Antigravity",
            "available": False,
            "source": "agy_cli",
            "updated_at": "2026-12-22T05:00:00Z",
            "error": "查询 agy usage 超时",
            "groups": [],
        }

    def fake_codex() -> dict[str, Any]:
        return {
            "platform": "codex",
            "label": "Codex",
            "available": False,
            "source": "codex_sessions",
            "updated_at": "2026-12-22T05:00:00Z",
            "error": "未检测到本地 Codex 会话记录",
            "plan_type": None,
            "groups": [],
        }

    monkeypatch.setattr(quota, "fetch_antigravity_quota", fake_agy)
    monkeypatch.setattr(quota, "fetch_codex_quota", fake_codex)
    monkeypatch.setattr(quota.time, "monotonic", lambda: now[0])
    monkeypatch.setenv("CHATROOM_QUOTA_TTL_SECONDS", "60")
    quota.clear_caches()

    r1 = client.get("/api/quota").json()
    assert r1["cache_ttl_seconds"] == 10
    assert calls["agy"] == 1

    # Within 10s stays cached
    now[0] += 5.0
    client.get("/api/quota")
    assert calls["agy"] == 1

    # After 10s retries (instead of waiting 60s)
    now[0] += 6.0
    client.get("/api/quota")
    assert calls["agy"] == 2
