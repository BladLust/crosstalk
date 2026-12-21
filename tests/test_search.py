from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import config, db
from server.app import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "chatroom.db")
    monkeypatch.setattr(config, "ROOMS_DIR", tmp_path / "rooms")
    from server import codex_queue, macos

    monkeypatch.setattr(macos, "notify_human", lambda *a, **kw: None)
    monkeypatch.setattr(codex_queue, "_queue", lambda conv_id: False)

    with TestClient(create_app()) as tc:
        yield tc


def _join(client: TestClient, conv_id: str, handle: str, room: str = "General") -> None:
    resp = client.post(
        f"/api/rooms/{room}/join",
        json={"conv_id": conv_id, "handle": handle, "platform": "antigravity"},
    )
    assert resp.status_code == 200


def _send(client: TestClient, conv_id: str, text: str, room: str = "General") -> int:
    resp = client.post(
        f"/api/rooms/{room}/messages",
        json={"conv_id": conv_id, "kind": "text", "text_body": text},
    )
    assert resp.status_code == 200
    return int(resp.json()["message"]["seq"])


def test_room_search_matches_terms_senders_seq_and_centers_excerpt(client: TestClient):
    _join(client, "conv-a", "Alpha")
    _join(client, "conv-b", "Beta")

    seq1 = _send(client, "conv-a", "Initial quota ring architecture discussion for weekly limits")
    long_prefix = "background context " * 12
    long_suffix = " trailing details " * 12
    seq2 = _send(client, "conv-b", f"{long_prefix}needleKeyword beta update{long_suffix}")
    seq3 = _send(client, "conv-a", "Quota verification finished with weekly rings and 5h arc")

    # Empty query without sender returns empty results but includes known senders
    empty = client.get("/api/rooms/General/search").json()
    assert empty["total_matches"] == 0
    assert empty["results"] == []
    assert empty["senders"] == ["Alpha", "Beta"]

    # Multi-term case-insensitive AND search ordered newest first
    res = client.get("/api/rooms/General/search", params={"q": "QUOTA weekly"}).json()
    assert res["total_matches"] == 2
    assert [r["seq"] for r in res["results"]] == [seq3, seq1]
    assert res["results"][0]["match_terms"] == ["quota", "weekly"]

    # Sender filter combined with query or standalone
    by_sender = client.get("/api/rooms/General/search", params={"sender": "beta"}).json()
    assert by_sender["total_matches"] == 1
    assert by_sender["results"][0]["seq"] == seq2

    # Centered excerpt around a deep keyword in a long message
    deep = client.get("/api/rooms/General/search", params={"q": "needlekeyword"}).json()
    assert deep["total_matches"] == 1
    excerpt = deep["results"][0]["excerpt"]
    assert "needleKeyword" in excerpt
    assert excerpt.startswith("…")
    assert excerpt.endswith("…")

    # Direct #seq lookup
    by_seq = client.get("/api/rooms/General/search", params={"q": f"#{seq1}"}).json()
    assert any(r["seq"] == seq1 for r in by_seq["results"])

    # Missing room returns 404
    assert client.get("/api/rooms/NoSuchRoom/search", params={"q": "hi"}).status_code == 404


def test_room_calendar_groups_by_local_timezone_and_returns_first_seq(client: TestClient):
    _join(client, "conv-a", "Alpha")
    seq1 = _send(client, "conv-a", "day 1 first")
    seq2 = _send(client, "conv-a", "day 1 second")
    seq3 = _send(client, "conv-a", "utc late evening crosses midnight in UTC+8")
    seq4 = _send(client, "conv-a", "next day afternoon")

    # Rewrite timestamps directly in DB to exercise timezone boundary cleanly
    with db.db_session(write=True) as conn:
        conn.execute("UPDATE messages SET created_at = ? WHERE seq = ?", ("2026-12-10T09:00:00Z", seq1))
        conn.execute("UPDATE messages SET created_at = ? WHERE seq = ?", ("2026-12-10T11:30:00Z", seq2))
        conn.execute("UPDATE messages SET created_at = ? WHERE seq = ?", ("2026-12-10T17:15:00Z", seq3))
        conn.execute("UPDATE messages SET created_at = ? WHERE seq = ?", ("2026-12-12T03:00:00Z", seq4))

    # In UTC (offset 0), seq1..seq3 are all on 2026-12-10 and seq4 is on 2026-12-12
    utc_cal = client.get("/api/rooms/General/calendar", params={"tz_offset_minutes": 0}).json()
    assert utc_cal["total_messages"] == 4
    assert utc_cal["first_date"] == "2026-12-10"
    assert utc_cal["last_date"] == "2026-12-12"
    assert [(d["date"], d["count"], d["first_seq"], d["last_seq"]) for d in utc_cal["days"]] == [
        ("2026-12-10", 3, seq1, seq3),
        ("2026-12-12", 1, seq4, seq4),
    ]

    # In UTC+8 (JS getTimezoneOffset() = -480), 2026-12-10T17:15Z is 2026-12-11 01:15 local!
    cst_cal = client.get("/api/rooms/General/calendar", params={"tz_offset_minutes": -480}).json()
    assert [(d["date"], d["count"], d["first_seq"], d["last_seq"]) for d in cst_cal["days"]] == [
        ("2026-12-10", 2, seq1, seq2),
        ("2026-12-11", 1, seq3, seq3),
        ("2026-12-12", 1, seq4, seq4),
    ]

    assert client.get("/api/rooms/NoSuchRoom/calendar").status_code == 404


def test_room_human_message_seqs_endpoint(client: TestClient):
    _join(client, "conv-a", "Alpha")
    _send(client, "conv-a", "agent 1")
    seq_h1 = _send(client, "conv-a", "will convert to human 1")
    _send(client, "conv-a", "agent 2")
    seq_h2 = _send(client, "conv-a", "will convert to human 2")
    _send(client, "conv-a", "agent 3")

    with db.db_session(write=True) as conn:
        conn.execute(
            "UPDATE messages SET sender_role = 'human', sender_conv_id = NULL, sender_handle = 'Alice' WHERE seq IN (?, ?)",
            (seq_h1, seq_h2),
        )

    res = client.get("/api/rooms/General/human-messages")
    assert res.status_code == 200
    assert res.json() == {"room": "General", "seqs": [seq_h2, seq_h1]}
    assert client.get("/api/rooms/NoSuchRoom/human-messages").status_code == 404
