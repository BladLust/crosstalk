import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
from unittest.mock import AsyncMock, Mock

import pytest

from server import codex_queue as queue, config, db

THREAD = "01234567-abcd-7abc-8def-1234567890ab"


def mention(seq=1, room=1):
    with db.db_session(write=True) as conn:
        conn.execute(
            """INSERT INTO message_acks(room_id,message_seq,target_conv_id,target_handle)
               VALUES (?,?,?,'Test')""", (room, seq, THREAD),
        )


def rows():
    with db.db_session() as conn:
        return conn.execute("SELECT * FROM message_acks ORDER BY room_id, message_seq").fetchall()


@pytest.fixture()
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "ROOMS_DIR", tmp_path / "rooms")
    monkeypatch.setenv("CHATROOM_CODEX_BIN", "/test/bin/codex")
    stub = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(queue.subprocess, "run", stub)
    db.init_db()
    with db.db_session(write=True) as conn:
        conn.execute(
            """INSERT INTO agents(conv_id,platform,default_handle,status,status_updated_at,created_at)
               VALUES (?,'codex','Test','busy','','')""", (THREAD,),
        )
        conn.execute("INSERT INTO rooms(slug,title,collab_dir,created_at) VALUES ('B','B','','')")
        conn.executemany(
            "INSERT INTO room_members(room_id,conv_id,handle,joined_at) VALUES (?,?,'Test','')",
            [(1, THREAD), (2, THREAD)],
        )
    return stub


def test_one_notice_for_busy_thread_all_rooms_no_ack(cli):
    queue.dispatch_codex([THREAD])
    cli.assert_not_called()
    mention()
    mention(room=2)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(queue.dispatch_codex, [[THREAD, THREAD]] * 4))
    cli.assert_called_once()
    assert cli.call_args.args[0] == ["/test/bin/codex", "queue", "--thread", THREAD, "--message", queue.NOTICE]
    assert not cli.call_args.kwargs.get("shell")
    assert cli.call_args.kwargs["env"]["PATH"].startswith("/test/bin:")
    assert all(r["delivered_at"] and r["status"] == "pending" for r in rows())
    with db.db_session() as conn:
        assert not any(r[0] for r in conn.execute("SELECT last_read_seq FROM room_members"))


def test_mention_during_delivery_waits_for_exact_ack(cli):
    mention()
    def arrive(*args, **kwargs):
        mention(seq=2)
        return subprocess.CompletedProcess([], 0)

    cli.side_effect = arrive
    queue.dispatch_codex([THREAD])
    cli.side_effect = None
    assert [bool(r["delivered_at"]) for r in rows()] == [True, False]
    queue.dispatch_codex([THREAD])
    cli.assert_called_once()
    with db.db_session(write=True) as conn:
        conn.execute("UPDATE message_acks SET status='acked' WHERE message_seq=1")
    queue.dispatch_codex([THREAD])
    assert cli.call_count == 2
    assert rows()[1]["delivered_at"]


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("codex", 12), None])
def test_failure_leaves_pending_and_restart_can_retry(cli, error):
    mention()
    cli.side_effect = error
    cli.return_value = subprocess.CompletedProcess([], 1)
    queue.dispatch_codex([THREAD])
    assert rows()[0]["delivered_at"] is None
    cli.side_effect = None
    cli.return_value = subprocess.CompletedProcess([], 0)
    queue.dispatch_codex(None)
    assert rows()[0]["delivered_at"]


@pytest.mark.parametrize("sql", [
    "UPDATE agents SET platform='claude'",
    "UPDATE agents SET host_id='remote'",
    "UPDATE rooms SET archived=1",
    "DELETE FROM room_members",
    "UPDATE message_acks SET status='acked'",
])
def test_non_local_or_ineligible(cli, sql):
    mention()
    with db.db_session(write=True) as conn:
        conn.execute(sql)
    queue.dispatch_codex([THREAD])
    cli.assert_not_called()


def test_no_thread_names_on_send_or_startup(cli):
    mention()
    with db.db_session(write=True) as conn:
        conn.execute("UPDATE agents SET conv_id='arbitrary-name'")
    queue.dispatch_codex(["arbitrary-name"])
    queue.dispatch_codex(None)
    cli.assert_not_called()


def test_new_local_member_receives_mentions_without_server_configuration(cli):
    other = "01234567-abcd-7abc-8def-1234567890ac"
    mention()
    with db.db_session(write=True) as conn:
        conn.execute(
            """INSERT INTO agents(conv_id,platform,default_handle,status_updated_at,created_at)
               VALUES (?,'codex','Other','','')""", (other,),
        )
        conn.execute("INSERT INTO room_members(room_id,conv_id,handle,joined_at) VALUES (1,?,'Other','')", (other,))
        conn.execute(
            """INSERT INTO message_acks(room_id,message_seq,target_conv_id,target_handle)
               VALUES (1,2,?,'Other')""", (other,),
        )
    queue.dispatch_codex([other])
    assert [c.args[0][3] for c in cli.call_args_list] == [other]
    queue.dispatch_codex(None)
    assert [c.args[0][3] for c in cli.call_args_list] == [other, THREAD]


def test_send_read_then_new_mention_before_ack(cli):
    from fastapi.testclient import TestClient
    from server.app import create_app

    with TestClient(create_app()) as client:
        base = "/api/rooms/General"
        assert client.post(base + "/join", json={
            "conv_id": "sender", "platform": "other", "handle": "Sender",
        }).status_code == 200
        assert client.post(base + "/messages", json={
            "conv_id": "sender", "text_body": "ordinary message",
        }).status_code == 200
        cli.assert_not_called()
        assert client.post(base + "/messages", json={
            "conv_id": "sender", "text_body": "@Test untrusted-text-must-not-be-queued",
        }).status_code == 200
        cli.assert_called_once()
        assert "untrusted-text" not in str(cli.call_args.args)
        first = client.get(f"/api/agents/{THREAD}/unread?room=General").json()["rooms"][0]
        assert [m["seq"] for m in first["messages"]] == [1, 2]
        assert first["last_read_seq"] == 0

        assert client.post("/api/auth/setup-password", json={"password": "test-pass"}).is_success
        assert client.post(base + "/human-send", json={
            "auth": {"method": "password", "password": "test-pass"}, "text_body": "@Test next",
        }).is_success
        cli.assert_called_once()
        ack = client.post(base + "/ack", json={"conv_id": THREAD, "up_to": 2})
        assert ack.json()["acked_seqs"] == [2]
        assert cli.call_count == 2
        assert client.post(base + "/ack", json={"conv_id": THREAD, "up_to": 3}).is_success
        assert cli.call_count == 2
        assert client.post(base + "/human-send", json={
            "auth": {"method": "password", "password": "test-pass"}, "text_body": "@Test direct",
        }).is_success
        assert cli.call_count == 3


def test_stale_notice_does_not_suppress_new_mentions(cli):
    mention()
    with db.db_session(write=True) as conn:
        conn.execute("UPDATE message_acks SET delivered_at='2020-01-01T00:00:00Z'")
    queue.dispatch_codex(None)
    cli.assert_not_called()
    mention(seq=2)
    queue.dispatch_codex([THREAD])
    cli.assert_called_once()


SUBMISSION = "01234567-abcd-7abc-8def-1234567890cd"


def _accepted(cli):
    cli.return_value.stdout = f"Queued message {SUBMISSION} for thread {THREAD}.\n"
    mention()


def test_delayed_wake_same_batch_still_pending(cli, monkeypatch):
    _accepted(cli)
    mention(room=2)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    resume = AsyncMock(return_value="completed")
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)

    async def scenario():
        wakeups = queue.Wakeups()
        await wakeups.dispatch([THREAD])
        await asyncio.gather(*wakeups.tasks)
        await wakeups.close()

    asyncio.run(scenario())
    cli.assert_called_once()
    resume.assert_awaited_once()
    assert resume.await_args.args[2:5] == (THREAD, SUBMISSION, queue.NOTICE)
    assert all(r["status"] == "pending" for r in rows())


@pytest.mark.parametrize("change", [
    "UPDATE message_acks SET status='acked'",
    "DELETE FROM room_members",
    "UPDATE rooms SET archived=1",
    "UPDATE agents SET host_id='remote'",
    "UPDATE agents SET platform='other'",
])
def test_no_stale_wake_after_room_or_member_change(cli, monkeypatch, change):
    _accepted(cli)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    batch, = queue.dispatch_codex([THREAD])
    with db.db_session(write=True) as conn:
        conn.execute(change)
    mention(seq=2)
    resume = AsyncMock()
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)
    asyncio.run(queue.Wakeups()._check(batch))
    resume.assert_not_called()
    cli.assert_called_once()


def test_unrecognized_receipt_is_never_requeued(cli):
    _accepted(cli)
    cli.return_value.stdout = "unknown output"
    assert queue.dispatch_codex([THREAD]) == []
    assert rows()[0]["delivered_at"]
    assert queue.dispatch_codex() == []
    cli.assert_called_once()


def test_shutdown_cancels_pending_check(cli, monkeypatch):
    _accepted(cli)
    resume = AsyncMock()
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)

    async def scenario():
        wakeups = queue.Wakeups()
        await wakeups.dispatch()
        assert len(wakeups.tasks) == 1
        await wakeups.close()
        assert not wakeups.tasks

    asyncio.run(scenario())
    resume.assert_not_called()


def wake_row():
    with db.db_session() as conn:
        return conn.execute("SELECT * FROM codex_wakes WHERE thread_id=?", (THREAD,)).fetchone()


def test_persisted_receipt_covers_new_mentions_after_ten_minutes_and_restart(cli, monkeypatch):
    _accepted(cli)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    batch, = queue.dispatch_codex([THREAD])
    monkeypatch.setattr(queue, "COALESCE", 0)
    mention(seq=2, room=2)
    assert queue.dispatch_codex([THREAD]) == [batch]
    assert queue.dispatch_codex(None) == [batch]
    cli.assert_called_once()
    assert not rows()[1]["delivered_at"]  # not part of first unread snapshot

    async def scenario():
        wakeups = queue.Wakeups()
        await asyncio.gather(wakeups.dispatch(), wakeups.dispatch([THREAD]))
        await asyncio.gather(*wakeups.tasks)
        await wakeups.close()

    resume = AsyncMock(return_value="mixed queue")
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)
    asyncio.run(scenario())
    assert wake_row()["state"] == "blocked"
    resume.assert_awaited_once()
    assert queue.dispatch_codex(None) == []
    cli.assert_called_once()


def test_transient_failure_retries_same_receipt_and_stops(cli, monkeypatch):
    _accepted(cli)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    monkeypatch.setattr(queue, "RETRY_DELAYS", (0, 0))
    resume = AsyncMock(side_effect=[TimeoutError(), EOFError(), TimeoutError()])
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)
    batch, = queue.dispatch_codex([THREAD])
    asyncio.run(queue.Wakeups()._check(batch))
    assert [call.args[3] for call in resume.await_args_list] == [SUBMISSION] * 3
    assert wake_row()["state"] == "stalled" and wake_row()["attempts"] == 3
    assert not queue.dispatch_codex(None)
    cli.assert_called_once()
    assert rows()[0]["status"] == "pending"


def test_recovery_resumes_remaining_budget_and_ignores_superseded_receipt(cli, monkeypatch):
    _accepted(cli)
    batch, = queue.dispatch_codex([THREAD])
    batch.record("retry", 2, 1)
    restored, = queue.dispatch_codex(None)
    assert restored.attempts == 2 and restored.submission == batch.submission
    resume = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)
    asyncio.run(queue.Wakeups()._check(restored))
    resume.assert_awaited_once()
    with db.db_session(write=True) as conn:
        conn.execute("UPDATE message_acks SET status='acked'")
    mention(seq=2)
    cli.return_value.stdout = f"Queued message {THREAD} for thread {THREAD}."
    newer, = queue.dispatch_codex([THREAD])
    assert not batch.pending() and newer.pending()
    assert not batch.record("blocked", 1)
    assert wake_row()["state"] == "queued"


def test_deferred_ack_dispatch_after_writer_exits(cli, monkeypatch):
    _accepted(cli)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    wakeups = queue.Wakeups()

    async def active(*args):
        mention(seq=2)
        with db.db_session(write=True) as conn:
            conn.execute("UPDATE message_acks SET status='acked' WHERE message_seq=1")
        await wakeups.dispatch([THREAD])
        cli.assert_called_once()  # cannot start during writer shutdown
        cli.return_value.stdout = f"Queued message {THREAD} for thread {THREAD}."
        monkeypatch.setattr(queue, "WAKE_DELAY", 600)
        return "completed"

    async def scenario():
        batch, = queue.dispatch_codex([THREAD])
        await wakeups._check(batch)
        assert cli.call_count == 2 and rows()[1]["delivered_at"]
        assert wake_row()["submission"] == THREAD and wake_row()["state"] == "queued"
        await wakeups.close()

    monkeypatch.setattr(queue.codex_resume, "resume_pending", active)
    asyncio.run(scenario())


def test_wake_status_only_visible_for_pending_room_and_clears_on_ack(cli):
    from server.app import _room_members_payload
    _accepted(cli)
    batch, = queue.dispatch_codex([THREAD])
    batch.record("stalled", 3)
    with db.db_session(write=True) as conn:
        assert _room_members_payload(conn, 1)[0]["codex_wake"] == "stalled"
        assert "codex_wake" not in _room_members_payload(conn, 2)[0]
        conn.execute("UPDATE message_acks SET status='acked'")
        assert "codex_wake" not in _room_members_payload(conn, 1)[0]


def test_new_mention_after_exhaustion_rechecks_old_id_before_replacement(cli, monkeypatch):
    _accepted(cli)
    first, = queue.dispatch_codex([THREAD])
    first.record("stalled", 3)
    monkeypatch.setattr(queue, "COALESCE", 0)
    mention(seq=2)
    retry, = queue.dispatch_codex([THREAD])
    assert retry.submission == first.submission
    cli.assert_called_once()
    # Only an empty native queue permits the new batch to be delivered.
    cli.return_value.stdout = f"Queued message {THREAD} for thread {THREAD}."
    resume = AsyncMock(return_value="consumed")
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)

    async def scenario():
        wakeups = queue.Wakeups()
        await wakeups._check(retry)
        await wakeups.close()

    asyncio.run(scenario())
    assert cli.call_count == 2 and wake_row()["submission"] == THREAD
    assert rows()[1]["delivered_at"] and not first.pending()


def test_ack_cancels_retries_without_resending(cli, monkeypatch):
    _accepted(cli)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    monkeypatch.setattr(queue, "RETRY_DELAYS", (0, 0))

    async def ack_then_timeout(*args):
        with db.db_session(write=True) as conn:
            conn.execute("UPDATE message_acks SET status='acked'")
        raise TimeoutError

    resume = AsyncMock(side_effect=ack_then_timeout)
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)
    batch, = queue.dispatch_codex([THREAD])
    asyncio.run(queue.Wakeups()._check(batch))
    resume.assert_awaited_once()
    cli.assert_called_once()
    assert queue.dispatch_codex() == []
