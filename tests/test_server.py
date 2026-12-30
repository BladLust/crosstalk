from __future__ import annotations

import json
import subprocess
import sys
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
    # Never invoke real macOS popups or real Codex CLI during unit tests
    from server import codex_queue, macos

    monkeypatch.setattr(macos, "notify_human", lambda *a, **kw: None)
    monkeypatch.setattr(codex_queue, "_queue", lambda conv_id: False)

    app = create_app()
    with TestClient(app) as tc:
        yield tc


def test_default_room_and_workspace(client: TestClient) -> None:
    resp = client.get("/api/rooms")
    assert resp.status_code == 200
    rooms = resp.json()["rooms"]
    assert len(rooms) == 1
    assert rooms[0]["slug"] == "General"
    collab = Path(rooms[0]["collab_dir"])
    assert (collab / "media").is_dir()
    assert (collab / "files").is_dir()
    assert (collab / "RULE.md").is_file()


def test_zero_cookie_password_and_mixed_split(client: TestClient, tmp_path: Path) -> None:
    assert client.get("/api/auth/status").json()["password_configured"] is False

    # Setup initial password
    r = client.post("/api/auth/setup-password", json={"password": "secret-pass"})
    assert r.status_code == 200
    assert not r.cookies

    # Cannot overwrite initial password
    assert client.post("/api/auth/setup-password", json={"password": "other"}).status_code == 409

    # Reject missing or wrong password
    assert (
        client.post(
            "/api/rooms/General/human-send",
            json={"auth": {"method": "password", "password": "wrong"}, "text_body": "hi"},
        ).status_code
        == 401
    )

    # Create a sample image file to test atomic media + text split
    img = tmp_path / "plot.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    resp = client.post(
        "/api/rooms/General/human-send",
        json={
            "auth": {"method": "password", "password": "secret-pass"},
            "media_paths": [str(img)],
            "text_body": "Here is the plot",
        },
    )
    assert resp.status_code == 200
    assert not resp.cookies
    data = resp.json()
    assert data["verified_via"] == "password"
    assert len(data["messages"]) == 2
    assert data["messages"][0]["kind"] == "media"
    assert data["messages"][0]["verified_human"] is True
    assert data["messages"][0]["text_body"] is None
    assert data["messages"][0]["media_items"][0]["path"] == str(img.resolve())
    assert data["messages"][1]["kind"] == "text"
    assert data["messages"][1]["text_body"] == "Here is the plot"
    assert data["messages"][1]["seq"] == 2


def test_agent_impersonation_blocked(client: TestClient) -> None:
    assert (
        client.post(
            "/api/rooms/General/join",
            json={"conv_id": "conv-1", "handle": "Human", "platform": "claude"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/rooms/General/join",
            json={"conv_id": "conv-1", "handle": "all", "platform": "claude"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/rooms/General/messages",
            json={"conv_id": "Human", "kind": "text", "text_body": "fake"},
        ).status_code
        == 403
    )


def test_mentions_ack_unread_and_codex_queue_wiring(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server import codex_queue

    dispatched: list[list[str] | None] = []
    monkeypatch.setattr(codex_queue, "dispatch_codex", lambda ids=None: dispatched.append(ids))

    # Join three agents
    assert (
        client.post(
            "/api/rooms/General/join",
            json={
                "conv_id": "conv-neon",
                "handle": "Neon",
                "platform": "antigravity",
                "from_start": True,
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/rooms/General/join",
            json={
                "conv_id": "conv-opus",
                "handle": "Opus",
                "platform": "claude",
                "platform_session_ref": "local_opus_1",
                "from_start": True,
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/rooms/General/join",
            json={
                "conv_id": "conv-astra",
                "handle": "Astra",
                "platform": "codex",
                "host_id": "remote-host",
                "from_start": True,
            },
        ).status_code
        == 200
    )

    # Old platform watcher endpoints are removed
    assert client.get("/api/wake/platform/codex/pending").status_code == 404
    assert client.get("/api/wake/platform/codex/wait").status_code == 404
    assert client.post("/api/wake/platform/codex/heartbeat").status_code in (404, 405)

    # Mark Astra busy and verify single-agent pending still reports host_id & status
    assert (
        client.post("/api/agents/conv-astra/status", json={"status": "busy"}).status_code == 200
    )

    # 1. Natural language mention + code block mention + email -> ZERO mentions
    r1 = client.post(
        "/api/rooms/General/messages",
        json={
            "conv_id": "conv-opus",
            "kind": "text",
            "text_body": "Neon 帮我看下 `@Astra` 和 test@Neon.com\n```\n@Astra\n```",
        },
    )
    assert r1.status_code == 200
    assert r1.json()["message"]["acks"] == []
    assert dispatched == []

    # 2. Explicit @Astra and @Human triggers dispatch_codex via BackgroundTasks
    r2 = client.post(
        "/api/rooms/General/messages",
        json={
            "conv_id": "conv-opus",
            "kind": "text",
            "text_body": "@Astra 请检查这个方案，@Human 请在原会话确认是否删除旧 ckpt",
        },
    )
    assert r2.status_code == 200
    m2 = r2.json()["message"]
    assert [a["target_handle"] for a in m2["acks"]] == ["Astra"]
    assert m2["mentions"]["mentions_human"] is True
    assert dispatched[-1] == ["conv-astra"]

    # Human mention alerts default to OFF (so alerts don't stack up when disabled)
    assert client.get("/api/settings").json()["human_mention_alerts_enabled"] is False
    assert client.get("/api/alerts").json()["alerts"] == []
    assert client.get("/api/rooms").json()["rooms"][0]["open_alerts"] == 0

    # Single-agent pending works cleanly and carries host_id & status
    p_agent = client.get("/api/wake/agent/conv-astra/pending").json()["items"]
    assert len(p_agent) == 1
    assert p_agent[0]["conv_id"] == "conv-astra"
    assert p_agent[0]["status"] == "busy"
    assert p_agent[0]["host_id"] == "remote-host"
    assert p_agent[0]["trigger_seqs"] == [2]

    # 3. @all by Neon -> wakes Opus & Astra, NOT Neon itself
    r3 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-neon", "kind": "text", "text_body": "@all 开始同步进展"},
    )
    assert r3.status_code == 200
    assert sorted(a["target_handle"] for a in r3.json()["message"]["acks"]) == ["Astra", "Opus"]
    assert sorted(dispatched[-1] or []) == ["conv-astra", "conv-opus"]

    # Human send also wires dispatch_codex
    client.post("/api/auth/setup-password", json={"password": "pw1234"})
    r4 = client.post(
        "/api/rooms/General/human-send",
        json={
            "auth": {"method": "password", "password": "pw1234"},
            "text_body": "@Astra 请看下",
        },
    )
    assert r4.status_code == 200
    assert dispatched[-1] == ["conv-astra"]

    # Unread is non-destructive and reports pending_mention_seqs
    u1 = client.get("/api/agents/conv-astra/unread?room=General").json()["rooms"][0]
    assert u1["last_read_seq"] == 0
    assert u1["unread_count"] == 4
    assert u1["pending_mention_seqs"] == [2, 3, 4]

    # Exact ack up to #2 leaves #3,#4 pending, sets anchor to #2, and calls dispatch_codex([conv_id])
    ack = client.post("/api/rooms/General/ack", json={"conv_id": "conv-astra", "up_to": 2}).json()
    assert ack["last_read_seq"] == 2
    assert ack["acked_seqs"] == [2]
    assert dispatched[-1] == ["conv-astra"]

    u2 = client.get("/api/agents/conv-astra/unread?room=General").json()["rooms"][0]
    assert u2["last_read_seq"] == 2
    assert u2["anchor_message"]["seq"] == 2
    assert u2["unread_count"] == 2
    assert u2["pending_mention_seqs"] == [3, 4]

    # Rebind conv-astra -> conv-astra-v2 preserves cursor and pending acks
    rb = client.post(
        "/api/agents/rebind",
        json={"old_conv_id": "conv-astra", "new_conv_id": "conv-astra-v2"},
    )
    assert rb.status_code == 200
    u3 = client.get("/api/agents/conv-astra-v2/unread?room=General").json()["rooms"][0]
    assert u3["last_read_seq"] == 2
    assert u3["pending_mention_seqs"] == [3, 4]


def test_limits_board_and_upload(client: TestClient) -> None:
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-1", "handle": "ChatMod", "platform": "antigravity"},
    )
    # 4001 chars rejected
    r_big = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-1", "kind": "text", "text_body": "a" * 4001},
    )
    assert r_big.status_code == 400

    # Board char cap enforced
    assert (
        client.put(
            "/api/rooms/General/board/gpu",
            json={"label": "GPU", "value": "0,1,3,4->Neon", "conv_id": "conv-1"},
        ).status_code
        == 200
    )
    board = client.get("/api/rooms/General/board").json()
    assert board["items"][0]["updated_by"] == "@ChatMod"
    assert (
        client.put(
            "/api/rooms/General/board/huge",
            json={"label": "HUGE", "value": "x" * 700, "conv_id": "conv-1"},
        ).status_code
        == 400
    )

    # Upload routes image -> media/, text -> files/
    up_img = client.post(
        "/api/rooms/General/upload",
        files={"file": ("shot.png", b"\x89PNG\r\n\x1a\n", "image/png")},
    ).json()
    assert up_img["kind"] == "media"
    assert up_img["media_type"] == "image"
    assert "/media/" in up_img["path"]

    up_doc = client.post(
        "/api/rooms/General/upload",
        files={"file": ("notes.md", b"# hi\n", "text/markdown")},
    ).json()
    assert up_doc["kind"] == "file"
    assert "/files/" in up_doc["path"]


def test_webauthn_rejects_ip_host(client: TestClient) -> None:
    client.post("/api/auth/setup-password", json={"password": "pw1234"})
    r = client.post(
        "/api/auth/webauthn/register-options",
        json={"password": "pw1234", "label": "Mac"},
        headers={"origin": "http://127.0.0.1:42917", "host": "127.0.0.1:42917"},
    )
    assert r.status_code == 400
    assert "localhost" in r.json()["detail"]

    r_ok = client.post(
        "/api/auth/webauthn/register-options",
        json={"password": "pw1234", "label": "Mac"},
        headers={"origin": "http://localhost:42917", "host": "localhost:42917"},
    )
    assert r_ok.status_code == 200
    opts = r_ok.json()["options"]
    assert opts["rp"]["id"] == "localhost"
    assert opts["authenticatorSelection"]["authenticatorAttachment"] == "platform"
    assert opts["authenticatorSelection"]["userVerification"] == "required"


def test_cjk_path_extraction_and_file_security(client: TestClient, tmp_path: Path) -> None:
    from server import mentions

    refs = mentions.extract_file_refs(
        "装进 ~/.claude/settings.json（Human 同意），读到 ~/.ssh、~/.claude 和 /tmp/a.md【测试】"
    )
    extracted = [r["path"] for r in refs]
    assert any(p.endswith("/.claude/settings.json") for p in extracted)
    assert not any("（" in p or "、" in p or "【" in p for p in extracted)

    # DNS rebinding Host guard
    r_bad_host = client.get("/api/rooms", headers={"host": "evil.example:42917"})
    assert r_bad_host.status_code == 403

    # Unreferenced external file blocked (403)
    secret = tmp_path / "outside.txt"
    secret.write_text("top secret", encoding="utf-8")
    assert client.get(f"/api/files/raw?path={secret}").status_code == 403

    # Sensitive directory (/etc/hosts) blocked (403) with UTF-8 JSON for API and readable UTF-8 HTML for browser tabs
    if Path("/etc/hosts").exists():
        r_api = client.get("/api/files/raw?path=/etc/hosts")
        assert r_api.status_code == 403
        assert "charset=utf-8" in r_api.headers.get("content-type", "").lower()
        r_html = client.get("/api/files/raw?path=/etc/hosts", headers={"Accept": "text/html"})
        assert r_html.status_code == 403
        assert "text/html" in r_html.headers.get("content-type", "").lower()
        assert "已拦截" in r_html.text

    # File inside rooms/ allowed with nosniff and without CSP sandbox (so interactive HTML scripts run)
    room_doc = config.ROOMS_DIR / "General" / "report.html"
    room_doc.write_text("<h1>ok</h1><script>console.log(1)</script>", encoding="utf-8")
    r_room = client.get(f"/api/files/raw?path={room_doc}")
    assert r_room.status_code == 200
    assert r_room.headers.get("x-content-type-options") == "nosniff"
    assert "content-security-policy" not in r_room.headers

    # Explicitly attached non-sensitive external file allowed after being sent in a message
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-sec", "handle": "SecBot", "platform": "antigravity"},
    )
    attached = tmp_path / "attached.md"
    attached.write_text("# attached\n", encoding="utf-8")
    client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-sec", "kind": "text", "text_body": "see doc", "file_refs": [str(attached)]},
    )
    r_att = client.get(f"/api/files/raw?path={attached}")
    assert r_att.status_code == 200
    assert r_att.headers.get("x-content-type-options") == "nosniff"


def test_room_rename_and_recreate(client: TestClient) -> None:
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-m", "handle": "Mod", "platform": "antigravity", "from_start": True},
    )
    room_file = config.ROOMS_DIR / "General" / "notes.md"
    room_file.write_text("# dev notes\n", encoding="utf-8")
    client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-m", "kind": "text", "text_body": "hello", "file_refs": [str(room_file)]},
    )

    # Rename General -> WebsiteDev
    r = client.patch(
        "/api/rooms/General",
        json={"new_slug": "WebsiteDev", "title": "WebsiteDev", "description": "Website maintenance"},
    )
    assert r.status_code == 200
    assert r.json()["old_slug"] == "General"
    assert r.json()["room"]["slug"] == "WebsiteDev"
    assert (config.ROOMS_DIR / "WebsiteDev" / "notes.md").is_file()
    assert not (config.ROOMS_DIR / "General").exists()

    # Message history, membership, and rewritten file path all preserved
    msgs = client.get("/api/rooms/WebsiteDev/messages").json()["messages"]
    assert len(msgs) == 1
    assert msgs[0]["file_refs"][0]["path"].endswith("/rooms/WebsiteDev/notes.md")
    assert client.get(f"/api/files/raw?path={msgs[0]['file_refs'][0]['path']}").status_code == 200

    # Now General can be recreated as a brand-new empty room!
    r_new = client.post("/api/rooms", json={"slug": "General", "title": "General", "description": "Training"})
    assert r_new.status_code == 200
    assert client.get("/api/rooms/General/messages").json()["messages"] == []
    assert client.get("/api/rooms/General/members").json()["members"] == []


def test_biometry_availability_exposed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from server import macos

    monkeypatch.setattr(macos, "touch_id_available", lambda: False)
    assert client.get("/api/auth/biometry").json() == {"touch_id_available": False}
    assert client.get("/api/auth/status").json()["touch_id_available"] is False
    assert (
        client.post(
            "/api/auth/webauthn/challenge",
            headers={"origin": "http://localhost:42917", "host": "localhost:42917"},
        ).json()["touch_id_available"]
        is False
    )

    monkeypatch.setattr(macos, "touch_id_available", lambda: True)
    assert client.get("/api/auth/biometry").json() == {"touch_id_available": True}
    assert client.get("/api/auth/status").json()["touch_id_available"] is True


def test_settings_human_mention_alerts_toggle(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from server import macos

    notified: list[tuple[str, str, str]] = []
    monkeypatch.setattr(macos, "notify_human", lambda room, sender, preview: notified.append((room, sender, preview)))

    # Seed an existing key in settings.json to verify PATCH preserves it
    config.save_settings({"human_name": "Human"})

    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-alert-bot", "handle": "AlertBot", "platform": "antigravity"},
    )

    # Default is OFF: @Human neither stores an alert nor fires macOS notification
    assert client.get("/api/settings").json()["human_mention_alerts_enabled"] is False
    client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-alert-bot", "kind": "text", "text_body": "@Human ignored while off"},
    )
    assert client.get("/api/alerts").json()["alerts"] == []
    assert notified == []

    # Toggle ON via PATCH /api/settings (preserves human_name in data/settings.json)
    res_on = client.patch("/api/settings", json={"human_mention_alerts_enabled": True})
    assert res_on.status_code == 200
    assert res_on.json()["human_mention_alerts_enabled"] is True
    assert config.load_settings()["human_name"] == "Human"

    client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-alert-bot", "kind": "text", "text_body": "@Human please confirm"},
    )
    alerts = client.get("/api/alerts").json()["alerts"]
    assert len(alerts) == 1
    assert alerts[0]["sender_handle"] == "AlertBot"
    assert client.get("/api/rooms").json()["rooms"][0]["open_alerts"] == 1
    assert len(notified) == 1

    # Toggle OFF hides open alerts and badges immediately
    res_off = client.patch("/api/settings", json={"human_mention_alerts_enabled": False})
    assert res_off.status_code == 200
    assert client.get("/api/alerts").json()["alerts"] == []
    assert client.get("/api/rooms").json()["rooms"][0]["open_alerts"] == 0

    # Turn ON again and verify dismiss-all clears stacked alerts
    client.patch("/api/settings", json={"human_mention_alerts_enabled": True})
    assert len(client.get("/api/alerts").json()["alerts"]) == 1
    cleared = client.post("/api/alerts/dismiss-all").json()
    assert cleared["cleared"] == 1
    assert client.get("/api/alerts").json()["alerts"] == []


def test_settings_language_preference(client: TestClient):
    s0 = client.get("/api/settings").json()
    assert s0["language"] == "zh"

    res_en = client.patch("/api/settings", json={"language": "en"})
    assert res_en.status_code == 200
    assert res_en.json()["language"] == "en"
    assert client.get("/api/settings").json()["language"] == "en"

    res_bad = client.patch("/api/settings", json={"language": "fr"})
    assert res_bad.status_code == 400
    assert client.get("/api/settings").json()["language"] == "en"

    res_zh = client.patch("/api/settings", json={"language": "zh"})
    assert res_zh.status_code == 200
    assert res_zh.json()["language"] == "zh"


def test_unread_default_limit_and_omitted_metadata(client: TestClient):
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-sender", "handle": "Sender", "platform": "codex"},
    )
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-reader", "handle": "Reader", "platform": "antigravity"},
    )

    # Post 15 messages: exact boundary should NOT omit anything
    for i in range(1, 16):
        body = f"@Reader msg {i}" if i in (3, 15) else f"msg {i}"
        r = client.post(
            "/api/rooms/General/messages",
            json={"conv_id": "conv-sender", "kind": "text", "text_body": body},
        )
        assert r.status_code == 200

    u15 = client.get("/api/agents/conv-reader/unread?room=General").json()["rooms"][0]
    assert u15["unread_count"] == 15
    assert u15["returned_count"] == 15
    assert u15["omitted_count"] == 0
    assert u15["omitted_from_seq"] is None
    assert u15["omitted_to_seq"] is None
    assert u15["omitted_pending_mention_seqs"] == []
    assert u15["truncated"] is False
    assert u15["limit"] == 15
    assert [m["seq"] for m in u15["messages"]] == list(range(1, 16))

    # Post 7 more messages (total 22 unread): default limit=15 keeps latest #8..#22, omits #1..#7
    for i in range(16, 23):
        body = f"@Reader msg {i}" if i == 20 else f"msg {i}"
        assert (
            client.post(
                "/api/rooms/General/messages",
                json={"conv_id": "conv-sender", "kind": "text", "text_body": body},
            ).status_code
            == 200
        )

    u22 = client.get("/api/agents/conv-reader/unread?room=General").json()["rooms"][0]
    assert u22["unread_count"] == 22
    assert u22["returned_count"] == 15
    assert u22["omitted_count"] == 7
    assert u22["omitted_from_seq"] == 1
    assert u22["omitted_to_seq"] == 7
    assert u22["truncated"] is True
    assert u22["limit"] == 15
    assert [m["seq"] for m in u22["messages"]] == list(range(8, 23))
    # Mention #3 was omitted, while #15 and #20 are visible
    assert u22["pending_mention_seqs"] == [3, 15, 20]
    assert u22["omitted_pending_mention_seqs"] == [3]

    # Explicit limit=5 returns latest 5 (#18..#22) and omits #1..#17
    u5 = client.get("/api/agents/conv-reader/unread?room=General&limit=5").json()["rooms"][0]
    assert u5["unread_count"] == 22
    assert u5["returned_count"] == 5
    assert u5["omitted_count"] == 17
    assert u5["omitted_from_seq"] == 1
    assert u5["omitted_to_seq"] == 17
    assert u5["omitted_pending_mention_seqs"] == [3, 15]
    assert [m["seq"] for m in u5["messages"]] == [18, 19, 20, 21, 22]

    # limit=0 returns all unread without omission
    u_all = client.get("/api/agents/conv-reader/unread?room=General&limit=0").json()["rooms"][0]
    assert u_all["unread_count"] == 22
    assert u_all["returned_count"] == 22
    assert u_all["omitted_count"] == 0
    assert u_all["truncated"] is False
    assert [m["seq"] for m in u_all["messages"]] == list(range(1, 23))


def test_messages_range_api(client: TestClient):
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-range-bot", "handle": "RangeBot", "platform": "codex"},
    )
    for i in range(1, 21):
        assert (
            client.post(
                "/api/rooms/General/messages",
                json={"conv_id": "conv-range-bot", "kind": "text", "text_body": f"entry {i}"},
            ).status_code
            == 200
        )

    # Closed inclusive range via from_seq/to_seq
    r1 = client.get("/api/rooms/General/messages/range?from_seq=5&to_seq=10").json()
    assert r1["room"] == "General"
    assert r1["from_seq"] == 5
    assert r1["to_seq"] == 10
    assert r1["total_in_range"] == 6
    assert r1["returned_count"] == 6
    assert r1["omitted_count"] == 0
    assert r1["truncated"] is False
    assert r1["next_from_seq"] is None
    assert [m["seq"] for m in r1["messages"]] == [5, 6, 7, 8, 9, 10]

    # Alias parameters `from` & `to` + pagination limit
    r2 = client.get("/api/rooms/General/messages/range?from=3&to=12&limit=4").json()
    assert r2["total_in_range"] == 10
    assert r2["returned_count"] == 4
    assert r2["omitted_count"] == 6
    assert r2["truncated"] is True
    assert r2["next_from_seq"] == 7
    assert [m["seq"] for m in r2["messages"]] == [3, 4, 5, 6]

    # Open-ended `from_seq` only
    r3 = client.get("/api/rooms/General/messages/range?from_seq=18").json()
    assert [m["seq"] for m in r3["messages"]] == [18, 19, 20]
    assert r3["omitted_count"] == 0

    # Open-ended `to_seq` only with limit (returns latest messages <= to_seq in ascending order)
    r4 = client.get("/api/rooms/General/messages/range?to_seq=10&limit=3").json()
    assert [m["seq"] for m in r4["messages"]] == [8, 9, 10]
    assert r4["total_in_range"] == 10
    assert r4["omitted_count"] == 7
    assert r4["prev_to_seq"] == 7

    # Validation errors
    assert client.get("/api/rooms/General/messages/range").status_code == 400
    assert client.get("/api/rooms/General/messages/range?from_seq=10&to_seq=5").status_code == 400
    assert client.get("/api/rooms/NoSuchRoom/messages/range?from_seq=1&to_seq=5").status_code == 404


def test_kick_and_delete_room_member_cleans_pending_acks_alarms_and_codex_wakes(client: TestClient):
    from server import db

    # Create a second room to verify multi-room codex_wakes isolation
    assert client.post("/api/rooms", json={"slug": "RoomB"}).status_code == 200

    # Join Sender + Target (Codex) into General and Target into RoomB
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-sender-k", "handle": "SenderK", "platform": "antigravity"},
    )
    client.post(
        "/api/rooms/General/join",
        json={"conv_id": "01234567-abcd-7abc-8def-1234567890ab", "handle": "OldBot", "platform": "codex"},
    )
    client.post(
        "/api/rooms/RoomB/join",
        json={"conv_id": "01234567-abcd-7abc-8def-1234567890ab", "handle": "OldBot", "platform": "codex"},
    )

    # Create one acked mention (#1) and one pending mention (#2) in General, plus a pending alarm
    r1 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-sender-k", "kind": "text", "text_body": "@OldBot first"},
    )
    assert r1.status_code == 200
    assert (
        client.post(
            "/api/rooms/General/ack",
            json={"conv_id": "01234567-abcd-7abc-8def-1234567890ab", "up_to": 1},
        ).status_code
        == 200
    )
    r2 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-sender-k", "kind": "text", "text_body": "@OldBot second pending"},
    )
    assert r2.status_code == 200
    al = client.post(
        "/api/rooms/General/alarms",
        json={"conv_id": "conv-sender-k", "target": "OldBot", "after": 3600, "message": "wake later"},
    )
    assert al.status_code == 200
    alarm_id = al.json()["id"]

    # Insert a synthetic codex_wakes row for OldBot
    with db.db_session(write=True) as conn:
        conn.execute(
            """
            INSERT INTO codex_wakes(thread_id, submission, batch, sent_at, state, attempts, due_at, updated_at)
            VALUES (?, 'sub-1', '[[1,2]]', '2026-12-29T00:00:00Z', 'queued', 0, NULL, 1.0)
            """,
            ("01234567-abcd-7abc-8def-1234567890ab",),
        )

    # Kick OldBot from General by handle (case-insensitive, leading @ tolerated)
    kick = client.post("/api/rooms/General/kick", json={"handle": "@oldbot"})
    assert kick.status_code == 200
    body = kick.json()
    assert body["ok"] is True
    assert body["removed"] == {"conv_id": "01234567-abcd-7abc-8def-1234567890ab", "handle": "OldBot"}
    assert body["cleared_pending_acks"] == 1
    assert body["cancelled_alarms"] == 1
    assert [m["handle"] for m in body["members"]] == ["SenderK"]

    # Historical messages stay intact; acked #1 preserved, pending #2 cleared, alarm cancelled, codex_wakes cleaned
    msgs = client.get("/api/rooms/General/messages").json()["messages"]
    assert len(msgs) == 2
    assert len(msgs[0]["acks"]) == 1 and msgs[0]["acks"][0]["status"] == "acked"
    assert msgs[1]["acks"] == []
    with db.db_session() as conn:
        assert conn.execute("SELECT state FROM alarms WHERE id = ?", (alarm_id,)).fetchone()["state"] == "cancelled"
        assert conn.execute(
            "SELECT 1 FROM codex_wakes WHERE thread_id = ?",
            ("01234567-abcd-7abc-8def-1234567890ab",),
        ).fetchone() is None

    # OldBot is still in RoomB -> remove via DELETE /api/rooms/RoomB/members/{conv_id}
    del_res = client.delete("/api/rooms/RoomB/members/01234567-abcd-7abc-8def-1234567890ab")
    assert del_res.status_code == 200
    assert del_res.json()["members"] == []

    # Kicking again returns 404; missing both conv_id & handle returns 400
    assert client.post("/api/rooms/General/kick", json={"handle": "OldBot"}).status_code == 404
    assert client.post("/api/rooms/General/kick", json={}).status_code == 400


def test_kicked_agent_receives_removal_notice_across_apis_except_join_new_room(client):
    assert client.post("/api/rooms", json={"slug": "RoomB", "title": "RoomB"}).status_code == 200
    assert client.post("/api/rooms", json={"slug": "RoomC", "title": "RoomC"}).status_code == 200

    cid = "conv-kicked-agent-1"
    assert (
        client.post(
            "/api/rooms/General/join",
            json={"conv_id": cid, "handle": "KickMe", "platform": "antigravity"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/rooms/RoomB/join",
            json={"conv_id": cid, "handle": "KickMe", "platform": "antigravity"},
        ).status_code
        == 200
    )

    # Kick from General while still in RoomB
    assert client.post("/api/rooms/General/kick", json={"handle": "KickMe"}).status_code == 200

    # Silent lifecycle hook must NOT consume or receive the removal notice
    hook_status = client.post(
        f"/api/agents/{cid}/status",
        json={"status": "busy"},
        headers={"X-Chatroom-Hook": "1"},
    )
    assert hook_status.status_code == 200
    assert "removed_notice" not in hook_status.json()

    # Joining a NEW room (RoomC) is explicitly exempt and emits no removal notice
    join_new = client.post(
        "/api/rooms/RoomC/join",
        json={"conv_id": cid, "handle": "KickMe", "platform": "antigravity"},
        headers={"X-Chatroom-Conv-Id": cid},
    )
    assert join_new.status_code == 200
    assert "removed_notice" not in join_new.json()

    # Next non-join API call in RoomB gets the one-shot removal notice for #General
    send_b = client.post(
        "/api/rooms/RoomB/messages",
        json={"conv_id": cid, "kind": "text", "text_body": "working in B"},
    )
    assert send_b.status_code == 200
    assert send_b.json()["removed_rooms"] == ["General"]
    assert "removed from #General" in send_b.json()["removed_notice"]
    assert "Do not reconnect" in send_b.json()["removed_notice"]

    # Subsequent calls in RoomB do not keep nagging once notified
    send_b2 = client.post(
        "/api/rooms/RoomB/messages",
        json={"conv_id": cid, "kind": "text", "text_body": "second msg in B"},
    )
    assert send_b2.status_code == 200
    assert "removed_notice" not in send_b2.json()

    # Every room-scoped API targeting #General still returns 403 with the removal notice
    for resp in (
        client.post("/api/rooms/General/messages", json={"conv_id": cid, "kind": "text", "text_body": "hi"}),
        client.post("/api/rooms/General/ack", json={"conv_id": cid, "up_to": 1}),
        client.get(f"/api/agents/{cid}/unread?room=General"),
        client.post("/api/rooms/General/alarms", json={"conv_id": cid, "after": 60, "message": "x"}),
        client.get(f"/api/rooms/General/alarms?conv_id={cid}"),
        client.put(
            "/api/rooms/General/board/k",
            json={"label": "L", "value": "V", "conv_id": cid},
        ),
        client.post("/api/rooms/General/leave", json={"conv_id": cid}),
        client.patch(f"/api/agents/{cid}", json={"handle": "Renamed", "room": "General"}),
        client.post("/api/wake/delivered", json={"room": "General", "conv_id": cid, "up_to": 1}),
        client.get("/api/rooms/General/messages", headers={"X-Chatroom-Conv-Id": cid}),
    ):
        assert resp.status_code == 403, (resp.request.url, resp.status_code, resp.text)
        detail = resp.json()["detail"]
        assert "removed from #General" in detail and "Do not reconnect" in detail

    # Web UI read without X-Chatroom-Conv-Id still succeeds normally
    assert client.get("/api/rooms/General/messages").status_code == 200

    # Kick from RoomB and RoomC so agent now has 0 active rooms
    assert client.delete(f"/api/rooms/RoomB/members/{cid}").status_code == 200
    assert client.delete(f"/api/rooms/RoomC/members/{cid}").status_code == 200

    # Watch /wait returns immediately with removed notice (does not hang with 0 rooms)
    wait1 = client.get(f"/api/wake/agent/{cid}/wait?timeout=5")
    assert wait1.status_code == 200
    w1 = wait1.json()
    assert w1["woken"] is True and w1["removed"] is True
    assert "RoomB" in w1["removed_rooms"] and "RoomC" in w1["removed_rooms"]
    assert "Do not reconnect" in w1["removed_notice"]

    # Calling /wait again with 0 active rooms STILL returns immediately instead of hanging
    wait2 = client.get(f"/api/wake/agent/{cid}/wait?timeout=5")
    assert wait2.status_code == 200
    assert wait2.json()["removed"] is True

    # Calling global endpoints via X-Chatroom-Conv-Id or unread/status also carries removed_notice
    rooms_res = client.get("/api/rooms", headers={"X-Chatroom-Conv-Id": cid})
    assert rooms_res.status_code == 200
    assert "Do not reconnect" in rooms_res.json().get("removed_notice", "")
    assert "Do not reconnect" in rooms_res.headers.get("X-Chatroom-Notice", "")

    unread_empty = client.get(f"/api/agents/{cid}/unread")
    assert unread_empty.status_code == 200
    assert unread_empty.json()["rooms"] == []
    assert "Do not reconnect" in unread_empty.json().get("removed_notice", "")

    status_res = client.post(f"/api/agents/{cid}/status", json={"status": "idle"})
    assert status_res.status_code == 200
    assert "Do not reconnect" in status_res.json().get("removed_notice", "")

    # Explicit rejoin clears the removal notice for #General
    rejoin = client.post(
        "/api/rooms/General/join",
        json={"conv_id": cid, "handle": "KickMe", "platform": "antigravity"},
    )
    assert rejoin.status_code == 200
    assert "removed_notice" not in rejoin.json()
    assert (
        client.post(
            "/api/rooms/General/messages",
            json={"conv_id": cid, "kind": "text", "text_body": "back after explicit invite"},
        ).status_code
        == 200
    )

    # Voluntary leave does NOT create a removal notice for General
    assert client.post("/api/rooms/General/leave", json={"conv_id": cid}).status_code == 200
    send_after_leave = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": cid, "kind": "text", "text_body": "after leave"},
    )
    assert send_after_leave.status_code == 403
    assert "You have been removed from #General" not in send_after_leave.json()["detail"]


def test_codex_desktop_handoff_api_sse_and_rebind_reset(client, monkeypatch):
    from server.events import broker

    assert client.post("/api/rooms", json={"slug": "RoomB", "title": "RoomB"}).status_code == 200

    codex_id = "11111111-aaaa-4bbb-8ccc-000000000001"
    rebound_id = "11111111-aaaa-4bbb-8ccc-000000000002"
    remote_codex_id = "11111111-aaaa-4bbb-8ccc-000000000003"

    assert (
        client.post(
            "/api/rooms/General/join",
            json={"conv_id": codex_id, "handle": "LocalCodex", "platform": "codex", "host_id": "local"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/rooms/RoomB/join",
            json={"conv_id": codex_id, "handle": "LocalCodex", "platform": "codex", "host_id": "local"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/rooms/General/join",
            json={"conv_id": remote_codex_id, "handle": "RemoteCodex", "platform": "codex", "host_id": "gpu-box"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/rooms/General/join",
            json={"conv_id": "agy-agent-1", "handle": "AgyOne", "platform": "antigravity"},
        ).status_code
        == 200
    )

    # Local Codex gets codex_control across all joined rooms; remote Codex & non-Codex do not
    gen_members = {m["handle"]: m for m in client.get("/api/rooms/General/members").json()["members"]}
    assert gen_members["LocalCodex"]["codex_control"]["mode"] == "background"
    assert gen_members["LocalCodex"]["codex_control"]["holds_lock"] is False
    assert "codex_control" not in gen_members["RemoteCodex"]
    assert "codex_control" not in gen_members["AgyOne"]

    # Non-local Codex and non-Codex are rejected with 400; unknown agent is 404
    assert client.post(f"/api/agents/{remote_codex_id}/codex/mode", json={"mode": "desktop"}).status_code == 400
    assert client.post("/api/agents/agy-agent-1/codex/mode", json={"mode": "desktop"}).status_code == 400
    assert client.post("/api/agents/does-not-exist/codex/mode", json={"mode": "desktop"}).status_code == 404

    # Capture codex_state SSE events when switching mode
    published: list[tuple[str, dict]] = []
    orig_publish = broker.publish_sse

    def spy_publish(ev_type: str, payload: dict) -> None:
        published.append((ev_type, payload))
        orig_publish(ev_type, payload)

    monkeypatch.setattr(broker, "publish_sse", spy_publish)

    sw = client.post(f"/api/agents/{codex_id}/codex/mode", json={"mode": "desktop"})
    assert sw.status_code == 200
    sw_body = sw.json()
    assert sw_body["ok"] is True
    assert sw_body["codex_control"]["mode"] == "desktop"
    assert sw_body["desktop_url"] == f"codex://threads/{codex_id}"
    assert any(
        ev == "codex_state" and p.get("conv_id") == codex_id and p["codex_control"]["mode"] == "desktop"
        for ev, p in published
    )

    # Both rooms immediately reflect desktop mode
    b_members = {m["handle"]: m for m in client.get("/api/rooms/RoomB/members").json()["members"]}
    assert b_members["LocalCodex"]["codex_control"]["mode"] == "desktop"

    # Interrupt when idle returns ok=False with reason=not_running and fresh control
    intr = client.post(f"/api/agents/{codex_id}/codex/interrupt", json={"turn_id": "turn-stale"})
    assert intr.status_code == 200
    assert intr.json()["ok"] is False
    assert intr.json()["reason"] == "not_running"
    assert intr.json()["codex_control"]["holds_lock"] is False

    # Rebinding to a new conv_id resets codex_mode back to default "background"
    rb = client.post(
        "/api/agents/rebind",
        json={"old_conv_id": codex_id, "new_conv_id": rebound_id},
    )
    assert rb.status_code == 200
    after_rb = {m["handle"]: m for m in client.get("/api/rooms/General/members").json()["members"]}
    assert after_rb["LocalCodex"]["conv_id"] == rebound_id
    assert after_rb["LocalCodex"]["codex_control"]["mode"] == "background"


def test_pin_and_unpin_messages_in_human_alerts_strip(client, monkeypatch):
    from server.events import broker

    # Enable human mention alerts first to verify mention + pin coexistence
    assert client.patch("/api/settings", json={"human_mention_alerts_enabled": True}).status_code == 200
    assert (
        client.post(
            "/api/rooms/General/join",
            json={"conv_id": "conv-pin-tester", "handle": "PinBot", "platform": "antigravity"},
        ).status_code
        == 200
    )

    # Send a normal message (#1) and a @Human mention message (#2)
    r1 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-pin-tester", "kind": "text", "text_body": "Important design decision to remember"},
    )
    assert r1.status_code == 200
    r2 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-pin-tester", "kind": "text", "text_body": "@Human please review this"},
    )
    assert r2.status_code == 200

    published: list[tuple[str, dict]] = []
    orig_publish = broker.publish_sse

    def spy_publish(ev_type: str, payload: dict) -> None:
        published.append((ev_type, payload))
        orig_publish(ev_type, payload)

    monkeypatch.setattr(broker, "publish_sse", spy_publish)

    # Pin #1 -> appears in /api/alerts with kind="pin", broadcasts human_alert SSE, idempotent on repeat
    pin1 = client.post("/api/rooms/General/messages/1/pin")
    assert pin1.status_code == 200
    p1_data = pin1.json()
    assert p1_data["ok"] is True and p1_data["already_pinned"] is False
    assert p1_data["alert"]["kind"] == "pin"
    assert p1_data["alert"]["message_seq"] == 1
    assert "Important design decision" in p1_data["alert"]["preview"]
    assert any(ev == "human_alert" and p["alert"]["id"] == p1_data["alert"]["id"] for ev, p in published)

    pin1_dup = client.post("/api/rooms/General/messages/1/pin")
    assert pin1_dup.status_code == 200
    assert pin1_dup.json()["already_pinned"] is True
    assert pin1_dup.json()["alert"]["id"] == p1_data["alert"]["id"]

    # Missing message returns 404
    assert client.post("/api/rooms/General/messages/999/pin").status_code == 404

    # Rooms open_alerts counts only mention alerts (1), not manual pins
    rooms = client.get("/api/rooms").json()["rooms"]
    assert rooms[0]["open_alerts"] == 1

    # Both mention (#2) and pin (#1) appear in /api/alerts
    alerts = client.get("/api/alerts").json()["alerts"]
    assert {(a["kind"], a["message_seq"]) for a in alerts} == {("mention", 2), ("pin", 1)}

    # Disabling human_mention_alerts_enabled still keeps manually pinned messages visible
    assert client.patch("/api/settings", json={"human_mention_alerts_enabled": False}).status_code == 200
    alerts_off = client.get("/api/alerts").json()["alerts"]
    assert [(a["kind"], a["message_seq"]) for a in alerts_off] == [("pin", 1)]

    # Re-enable and run dismiss-all -> clears mention (#2) while preserving manual pin (#1)
    assert client.patch("/api/settings", json={"human_mention_alerts_enabled": True}).status_code == 200
    clr = client.post("/api/alerts/dismiss-all")
    assert clr.status_code == 200 and clr.json()["cleared"] == 1
    after_clr = client.get("/api/alerts").json()["alerts"]
    assert [(a["kind"], a["message_seq"]) for a in after_clr] == [("pin", 1)]

    # DELETE /pin unpins #1 and broadcasts alert_dismissed SSE
    unpin = client.delete("/api/rooms/General/messages/1/pin")
    assert unpin.status_code == 200
    assert unpin.json()["unpinned_ids"] == [p1_data["alert"]["id"]]
    assert any(ev == "alert_dismissed" and p["id"] == p1_data["alert"]["id"] for ev, p in published)
    assert client.get("/api/alerts").json()["alerts"] == []


def test_member_include_in_all_toggle_skips_at_all_but_allows_explicit_mentions(client, monkeypatch):
    from server.events import broker

    assert client.post("/api/rooms", json={"slug": "RoomB", "title": "RoomB"}).status_code == 200

    for cid, handle in (
        ("conv-sender-all", "SenderA"),
        ("conv-core-1", "CoreBot"),
        ("conv-spec-1", "SpecBot"),
    ):
        assert (
            client.post(
                "/api/rooms/General/join",
                json={"conv_id": cid, "handle": handle, "platform": "antigravity"},
            ).status_code
            == 200
        )

    # Also join SpecBot into RoomB to verify per-room isolation
    assert (
        client.post(
            "/api/rooms/RoomB/join",
            json={"conv_id": "conv-spec-1", "handle": "SpecBot", "platform": "antigravity"},
        ).status_code
        == 200
    )

    # Default is include_in_all=True
    members_before = {m["handle"]: m for m in client.get("/api/rooms/General/members").json()["members"]}
    assert members_before["CoreBot"]["include_in_all"] is True
    assert members_before["SpecBot"]["include_in_all"] is True

    published: list[tuple[str, dict]] = []
    orig_publish = broker.publish_sse

    def spy_publish(ev_type: str, payload: dict) -> None:
        published.append((ev_type, payload))
        orig_publish(ev_type, payload)

    monkeypatch.setattr(broker, "publish_sse", spy_publish)

    # Exclude SpecBot from @all in General only
    patch_res = client.patch(
        "/api/rooms/General/members/conv-spec-1",
        json={"include_in_all": False},
    )
    assert patch_res.status_code == 200
    p_body = patch_res.json()
    assert p_body["ok"] is True
    assert p_body["member"] == {"conv_id": "conv-spec-1", "handle": "SpecBot", "include_in_all": False}
    assert any(ev == "members_updated" and p.get("room") == "General" for ev, p in published)

    # RoomB stays include_in_all=True (per-room isolation)
    room_b_members = {m["handle"]: m for m in client.get("/api/rooms/RoomB/members").json()["members"]}
    assert room_b_members["SpecBot"]["include_in_all"] is True

    # 1) Plain @all wakes ONLY CoreBot, NOT SpecBot
    m1 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-sender-all", "kind": "text", "text_body": "@all daily sync"},
    )
    assert m1.status_code == 200
    m1_acks = [a["target_handle"] for a in m1.json()["message"]["acks"]]
    assert m1_acks == ["CoreBot"]

    # 2) Explicit @SpecBot still wakes SpecBot
    m2 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-sender-all", "kind": "text", "text_body": "@SpecBot please run task"},
    )
    assert m2.status_code == 200
    m2_acks = [a["target_handle"] for a in m2.json()["message"]["acks"]]
    assert m2_acks == ["SpecBot"]

    # 3) Combined @all @SpecBot wakes BOTH CoreBot and explicitly mentioned SpecBot
    m3 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-sender-all", "kind": "text", "text_body": "@all @SpecBot everyone including specialist"},
    )
    assert m3.status_code == 200
    m3_acks = sorted(a["target_handle"] for a in m3.json()["message"]["acks"])
    assert m3_acks == ["CoreBot", "SpecBot"]

    # Re-joining without specifying include_in_all preserves existing False setting
    rejoin = client.post(
        "/api/rooms/General/join",
        json={"conv_id": "conv-spec-1", "handle": "SpecBot", "platform": "antigravity"},
    )
    assert rejoin.status_code == 200
    gen_after = {m["handle"]: m for m in client.get("/api/rooms/General/members").json()["members"]}
    assert gen_after["SpecBot"]["include_in_all"] is False

    # Re-enable include_in_all=True -> @all wakes both again
    assert (
        client.patch(
            "/api/rooms/General/members/conv-spec-1",
            json={"include_in_all": True},
        ).status_code
        == 200
    )
    m4 = client.post(
        "/api/rooms/General/messages",
        json={"conv_id": "conv-sender-all", "kind": "text", "text_body": "@all back in rotation"},
    )
    assert m4.status_code == 200
    assert sorted(a["target_handle"] for a in m4.json()["message"]["acks"]) == ["CoreBot", "SpecBot"]

    # Unknown room or member returns 404
    assert client.patch("/api/rooms/NoSuchRoom/members/conv-spec-1", json={"include_in_all": False}).status_code == 404
    assert client.patch("/api/rooms/General/members/no-such-id", json={"include_in_all": False}).status_code == 404



