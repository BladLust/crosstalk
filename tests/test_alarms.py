from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from cli.chatroom_cli import build_parser
from server import alarms, codex_queue, config, db
from server.app import create_app
from server.events import broker

CID = "01234567-abcd-7abc-8def-1234567890ab"
BASE = "/api/rooms/General"
URL = BASE + "/alarms"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "ROOMS_DIR", tmp_path / "rooms")
    queue = Mock(return_value=True)
    monkeypatch.setattr(codex_queue, "_queue", queue)
    with TestClient(create_app()) as client:
        for cid, name, platform in ((CID, "Test", "codex"), ("agy", "Neon", "antigravity"),
                                    ("local_c", "Opus", "claude")):
            assert client.post(BASE + "/join", json={
                "conv_id": cid, "handle": name, "platform": platform,
            }).is_success
        yield client, queue


def add(c, **kwargs):
    r = c.post(URL, json={"conv_id": CID, **kwargs})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def messages(slug="General"):
    with db.db_session() as conn:
        return [db.serialize_message(conn, m) for m in conn.execute("""
            SELECT * FROM messages WHERE room_id=(SELECT id FROM rooms WHERE slug=?) ORDER BY seq
            """, (slug,))]


def drain(c):
    async def wait():
        tasks = tuple(c.app.state.alarms.tasks)
        if tasks:
            await asyncio.gather(*tasks)
    c.portal.call(wait)


def test_named_once_exact_ack_no_user_text_as_prompt(env):
    c, queue = env
    note = "看 @all 的对比结果 @Human /tmp/test.txt"
    add(c, name="done", message=note)
    event = {"name": "done", "event_id": "abc"}
    assert c.post(URL + "/trigger", json={"name": "other"}).json()["matched"] == []
    assert c.post(URL + "/trigger", json=event).json()["matched"] == [1]
    inbox = c.get(f"/api/agents/{CID}/unread").json()["rooms"][0]
    assert inbox["pending_mention_seqs"] == [1]
    msg = inbox["messages"][0]
    assert note in msg["text_body"] and not msg["verified_human"]
    assert msg["file_refs"] == [] and msg["mentions"]["resolved"] == ["Test"]
    assert len(msg["acks"]) == 1 and msg["acks"][0]["delivered_at"]
    assert note not in str(queue.call_args)
    assert c.get("/api/alerts").json()["alerts"] == []
    add(c, name="done")
    assert c.post(URL + "/trigger", json=event).json()["duplicate"]
    assert not c.get(f"/api/wake/agent/{CID}/pending?cooldown=0").json()["items"]
    codex_queue.dispatch_codex(None)
    assert c.post(BASE + "/ack", json={"conv_id": CID, "up_to": 1}).json()["acked_seqs"] == [1]
    queue.assert_called_once()


def test_pending_alarm_never_suppresses_new_mentions(env):
    c, queue = env
    add(c, name="done")
    c.post(URL + "/trigger", json={"name": "done"})
    drain(c)
    assert c.post(BASE + "/messages", json={"conv_id": "agy", "text_body": "@Test hello"}).is_success
    assert queue.call_count == 2
    assert c.get(f"/api/agents/{CID}/unread").json()["rooms"][0]["pending_mention_seqs"] == [1, 2]


def test_reconnect_cannot_claim_a_missed_wake(env, monkeypatch):
    c, _ = env
    monkeypatch.setattr(alarms, "JITTER", 0.3)
    add(c, name="signal", conv_id="agy")

    async def reconnect():
        first = broker.register_agent_waiter("agy")
        new = None
        try:
            await asyncio.to_thread(c.post, URL + "/trigger", json={"name": "signal"})
            await asyncio.wait_for(first.wait(), 1)
            broker.unregister_agent_waiter("agy", first)
            new = broker.register_agent_waiter("agy")
            c.app.state.alarms.collect("agy", new, {"items": []})
        finally:
            broker.unregister_agent_waiter("agy", new or first)

    c.portal.call(reconnect)
    drain(c)
    assert messages() == []
    assert len(messages("ChatroomCtrl")) == 1


def test_crash_no_redrive_and_recurrence_phase(env):
    c, queue = env
    add(c, after=60)
    add(c, every=60, count=5)
    add(c, name="failure", timeout=60)
    with db.db_session(write=True) as conn:
        due = time.time() + 60
        conn.execute("UPDATE alarms SET next_at=?", (due,))
        alarms.reserve(conn, conn.execute("SELECT * FROM alarms WHERE id=1").fetchone(), due)
    instance = alarms.Scheduler()
    assert instance.tick(due + 121, startup=True) == pytest.approx(due + 180)
    instance.tick(due + 125)
    queue.assert_not_called()
    assert messages() == []
    missed = messages("ChatroomCtrl")
    assert len(missed) == 3 and all(not m["acks"] for m in missed)
    assert any("3 次" in m["text_body"] for m in missed)
    active = c.get(URL, params={"conv_id": CID}).json()["alarms"]
    assert len(active) == 1 and active[0]["remaining"] == 2
    assert c.delete(URL + "/2", params={"conv_id": CID}).is_success
    assert not c.get(URL, params={"conv_id": CID}).json()["alarms"]


def test_queue_failure_and_offline_go_to_control_only(env):
    c, queue = env
    queue.return_value = False
    for target in ["Test", "Neon", "Opus"]:
        add(c, name="stop", target=target)
    c.post(URL + "/trigger", json={"name": "stop"})
    drain(c)
    assert messages() == []
    assert len(messages("ChatroomCtrl")) == 3
    codex_queue.dispatch_codex(None)
    queue.assert_called_once()
    with db.db_session() as conn:
        assert conn.execute("SELECT COUNT(*) FROM message_acks").fetchone()[0] == 0


@pytest.mark.parametrize("cid", ["local_c", "agy"])
def test_ready_waiter_receives_once(env, cid, monkeypatch):
    c, queue = env
    connected = Event()
    original = broker.register_agent_waiter

    def connected_waiter(target):
        result = original(target)
        connected.set()
        return result

    monkeypatch.setattr(broker, "register_agent_waiter", connected_waiter)
    add(c, name="task", conv_id=cid)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(c.get, f"/api/wake/agent/{cid}/wait?timeout=3")
        assert connected.wait(2)
        c.post(URL + "/trigger", json={"name": "task"})
        response = result.result(timeout=4).json()
    assert response["woken"] and response["items"][0]["trigger_seqs"] == [1]
    assert c.get(f"/api/wake/agent/{cid}/pending?cooldown=0").json()["items"] == []
    assert len(messages()) == 1
    queue.assert_not_called()


def test_real_timer_and_no_retry_on_ack(env):
    c, queue = env
    hit = Event()
    queue.side_effect = lambda *args: hit.set() or True
    add(c, after=1)
    assert hit.wait(4)
    drain(c)
    assert c.get(URL, params={"conv_id": CID, "history": True}).json()["alarms"][0]["last_result"] == "sent"
    assert len(messages()) == 1
    assert c.post(BASE + "/ack", json={"conv_id": CID, "up_to": 1}).is_success
    queue.assert_called_once()


def test_at_taipei_and_cli():
    now = datetime.fromisoformat("2026-12-14T09:00:00+08:00").timestamp()
    for at in ("08:00", "2026-12-15T00:00:00Z", "2026-12-15T08:00"):
        assert alarms.schedule(alarms.AlarmRequest(conv_id=CID, at=at), now) == now + 23 * 3600
    parser = build_parser()
    assert parser.parse_args(["alarm", "every", "4h", "--count", "3"]).value == 14400
    assert parser.parse_args(["alarm", "on", "done", "--timeout", "40m"]).timeout == 2400
    assert parser.parse_args(["alarm", "trigger", "done", "--room", "test"]).value == "done"


def test_validation_and_missing_member(env):
    c, _ = env
    for bad in [{"after": -1}, {"name": ""}, {"name": "a", "after": 1}, {"at": "bad"},
                {"after": 1, "count": 3}, {"after": 2, "timeout": 1}]:
        assert c.post(URL, json={"conv_id": CID, **bad}).status_code == 422
    assert c.post(URL, json={"conv_id": "stranger", "after": 3}).status_code == 403
    assert c.post(URL, json={"conv_id": CID, "after": 3, "target": "absent"}).status_code == 404
