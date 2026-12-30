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


def test_migrate_local_mode_once_and_reject_other_hosts(cli):
    with db.db_session(write=True) as conn:
        conn.execute("ALTER TABLE agents DROP COLUMN codex_mode")
    db.init_db()
    w = queue.Wakeups()
    assert w.get_control(THREAD) == {
        "mode": "background", "runtime_state": "idle", "holds_lock": False,
        "turn_id": None, "started_at": None,
    }
    with pytest.raises(ValueError):
        asyncio.run(w.set_mode(THREAD, "off"))
    asyncio.run(w.set_mode(THREAD, "desktop"))
    db.init_db()
    assert queue.Wakeups().get_control(THREAD)["mode"] == "desktop"
    with db.db_session(write=True) as conn:
        conn.execute("UPDATE agents SET host_id='remote'")
    with pytest.raises(ValueError):
        asyncio.run(w.set_mode(THREAD, "background"))


def test_desktop_enqueues_once_and_background_rechecks_exact_receipt(cli, monkeypatch):
    _accepted(cli)
    resume = AsyncMock(return_value="completed")
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)

    async def scenario():
        w = queue.Wakeups()
        await w.set_mode(THREAD, "desktop")
        await w.dispatch([THREAD])
        assert rows()[0]["delivered_at"] and wake_row()["due_at"] is None
        assert not w.tasks
        mention(room=2)
        await w.dispatch([THREAD])
        await w.close()
        recovered = queue.Wakeups()
        await recovered.dispatch()
        assert not recovered.tasks
        await recovered.set_mode(THREAD, "background")
        await asyncio.gather(*recovered.tasks)
        await recovered.close()

    asyncio.run(scenario())
    cli.assert_called_once()
    resume.assert_awaited_once()
    assert resume.await_args.args[2:5] == (THREAD, SUBMISSION, queue.NOTICE)


def test_desktop_cancels_persisted_retry_and_rejects_late_timer(cli, monkeypatch):
    _accepted(cli)
    batch, = queue.dispatch_codex([THREAD])
    assert batch.record("retry", 1, queue.time.time() + 600)
    resume = AsyncMock(return_value="completed")
    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)

    async def scenario():
        w = queue.Wakeups()
        await w.dispatch()
        old, = w.tasks
        await w.set_mode(THREAD, "desktop")
        assert not batch.pending() and not batch.record("retry", 2, 1)
        assert wake_row()["due_at"] is None and not w.tasks
        await w.set_mode(THREAD, "background")
        await asyncio.gather(*w.tasks)
        assert old.cancelled()
        await w.close()

    asyncio.run(scenario())
    cli.assert_called_once()
    resume.assert_awaited_once()


def test_background_rechecks_receipt_when_paused_handshake_is_still_closing(cli, monkeypatch):
    _accepted(cli)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    w = queue.Wakeups()
    attempts = []
    started, paused, closing, release, retried = (asyncio.Event() for _ in range(5))

    async def resume(binary, env, thread, submission, notice, pending, on_started):
        attempts.append(submission)
        if len(attempts) == 1:
            started.set()
            await paused.wait()
            assert not pending()
            closing.set()
            await release.wait()
            return "no longer pending"
        retried.set()
        return "completed"

    monkeypatch.setattr(queue.codex_resume, "resume_pending", resume)

    async def scenario():
        await w.dispatch()
        await started.wait()
        await w.set_mode(THREAD, "desktop")
        paused.set()
        await closing.wait()
        await w.set_mode(THREAD, "background")
        assert w.get_control(THREAD)["runtime_state"] == "starting"
        release.set()
        await retried.wait()
        await asyncio.gather(*w.tasks)
        await w.close()

    async def bounded():
        await asyncio.wait_for(scenario(), timeout=2)

    asyncio.run(bounded())
    assert attempts == [SUBMISSION, SUBMISSION]
    cli.assert_called_once()


@pytest.mark.parametrize("action", ["wait", "interrupt", "reject", "timeout"])
def test_writer_survives_ack_and_handoff_waits_for_exit(cli, monkeypatch, action):
    _accepted(cli)
    monkeypatch.setattr(queue, "WAKE_DELAY", 0)
    events = []
    w = queue.Wakeups(lambda thread: events.append(w.get_control(thread)))
    live, finished, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    session = Mock(thread=THREAD, turn="current", completed=None)

    async def interrupt(turn_id):
        assert turn_id == "current"
        if action == "reject":
            return False
        if action == "timeout":
            await release.wait()
        session.completed = "interrupted"
        finished.set()
        return True

    async def run(*args):
        args[-1](session)
        live.set()
        await release.wait()
        return session.completed or "completed"

    session.interrupt = AsyncMock(side_effect=interrupt)
    monkeypatch.setattr(queue.codex_resume, "resume_pending", run)

    async def scenario():
        assert (await w.interrupt(THREAD, "current"))["reason"] == "not_running"
        await w.dispatch()
        await asyncio.wait_for(live.wait(), 2)
        assert [c["runtime_state"] for c in events] == ["starting", "running"]
        assert all(c["holds_lock"] and c["started_at"] for c in events)
        with db.db_session(write=True) as conn:
            conn.execute("UPDATE message_acks SET status='acked'")
        await w.dispatch([THREAD])
        assert w.get_control(THREAD)["turn_id"] == "current"
        assert (await w.interrupt(THREAD, "old"))["reason"] == "turn_mismatch"
        assert (await w.interrupt(SUBMISSION, "current"))["reason"] == "not_running"
        assert w.get_control(THREAD)["mode"] == "background"
        session.interrupt.assert_not_called()
        if action == "wait":
            assert (await w.set_mode(THREAD, "desktop"))["runtime_state"] == "running"
            session.interrupt.assert_not_called()
        elif action == "interrupt":
            handoff = asyncio.create_task(w.interrupt(THREAD, "current"))
            await asyncio.wait_for(finished.wait(), 2)
            assert not handoff.done() and w.get_control(THREAD)["holds_lock"]
            assert w.get_control(THREAD)["runtime_state"] == "interrupting"
            session.interrupt.assert_awaited_once()
        else:
            monkeypatch.setattr(queue, "INTERRUPT_TIMEOUT", 0.05)
            reason = "timeout" if action == "timeout" else "interrupt_failed"
            assert await w.interrupt(THREAD, "current") == {"ok": False, "reason": reason}
            assert w.get_control(THREAD)["runtime_state"] == "running"
        assert w.get_control(THREAD)["mode"] == "desktop"
        assert w.get_control(THREAD)["holds_lock"]
        release.set()
        await asyncio.gather(*w.tasks)
        assert events[-1] == {"mode": "desktop", "runtime_state": "idle",
                              "turn_id": None, "started_at": None, "holds_lock": False}
        if action == "interrupt":
            assert await handoff == {"ok": True, "control": events[-1]}
        await w.close()

    asyncio.run(scenario())
