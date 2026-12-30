import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from server import codex_resume, codex_queue as queue

THREAD = "01234567-abcd-7abc-8def-1234567890ab"
RECEIPT = "01234567-abcd-7abc-8def-1234567890cd"
ITEM = {"id": RECEIPT, "input": [{"type": "text", "text": queue.NOTICE}]}


def rpc(*replies):
    """Feed interleaved responses/notifications as app-server stdio would."""
    proc = Mock(returncode=0)
    proc.stdout.readline = AsyncMock(side_effect=[json.dumps(x).encode() + b"\n" for x in replies])
    proc.stdin.drain = AsyncMock()
    proc.communicate = AsyncMock()
    return proc


def messages(proc):
    return [json.loads(c.args[0]) for c in proc.stdin.write.call_args_list]


def run(monkeypatch, proc, pending=True):
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    outcome = asyncio.run(codex_resume.resume_pending(
        "/test/bin/codex", {}, THREAD, RECEIPT, queue.NOTICE, lambda: pending,
    ))
    proc.stdin.close.assert_called_once()
    proc.communicate.assert_awaited_once()
    return outcome


def ready(items=None, *, status="notLoaded", cursor=None):
    return [
        {"id": 1, "result": {}},
        {"id": 2, "result": {"thread": {"id": THREAD, "status": {"type": status}}}},
        {"id": 3, "result": {"data": [ITEM] if items is None else items, "nextCursor": cursor}},
    ]


def test_exact_receipt_only_one_resume_no_injected_input_or_approval(monkeypatch):
    turn = {"threadId": THREAD, "turn": {"id": "turn1", "status": "completed"}}
    proc = rpc(
        *ready(),
        {"method": "turn/started", "params": turn},
        {"id": 4, "result": {}},
        {"method": "item/commandExecution/requestApproval", "id": 5},
        {"method": "turn/completed", "params": dict(turn, threadId="other")},
        {"method": "turn/completed", "params": turn},
    )
    assert run(monkeypatch, proc) == "completed"
    sent = messages(proc)
    assert [m.get("method") for m in sent] == [
        "initialize", "initialized", "thread/read", "thread/queue/list", "thread/resume", None,
    ]
    assert sent[2]["params"] == {"threadId": THREAD, "includeTurns": False}
    assert sent[4]["params"] == {"threadId": THREAD, "excludeTurns": True}
    assert sent[-1]["id"] == 5 and "error" in sent[-1]
    assert proc.stdout.readline.await_count == 8


@pytest.mark.parametrize("status", ["idle", "active", "systemError"])
def test_loaded_thread_left_alone(monkeypatch, status):
    proc = rpc(*ready(status=status))
    assert run(monkeypatch, proc) == "already loaded"
    assert messages(proc)[-1]["method"] == "thread/read"


@pytest.mark.parametrize("items,cursor,pending", [
    ([], None, True),
    ([dict(ITEM, id="newer")], None, True),
    ([ITEM, dict(ITEM, id="other")], None, True),
    ([ITEM], "more", True),
    ([dict(ITEM, input=[{"type": "text", "text": "human input"}])], None, True),
    ([ITEM], None, False),  # ACK during RPC
])
def test_skip_consumed_replaced_mixed_or_acked(monkeypatch, items, cursor, pending):
    proc = rpc(*ready(items, cursor=cursor))
    run(monkeypatch, proc, pending)
    assert messages(proc)[-1]["method"] == "thread/queue/list"


def test_desktop_writer_wins_without_retry(monkeypatch):
    proc = rpc(*ready(), {"id": 4, "error": {
        "code": -32600, "message": "thread already has an active writer",
    }})
    assert run(monkeypatch, proc) == "owned by another client"
    assert [m["method"] for m in messages(proc)].count("thread/resume") == 1


def resumed(monkeypatch, *, items=None, status="idle"):
    # Zero grace deterministically exercises the silent auto-drain path.
    monkeypatch.setattr(codex_resume, "AUTO_START_GRACE", 0)
    return [
        *ready(), {"id": 4, "result": {}},
        {"id": 5, "result": {"thread": {"id": THREAD, "status": {"type": status}}}},
        {"id": 6, "result": {"data": [ITEM] if items is None else items, "nextCursor": None}},
    ]


START = {"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "t"}}}
DONE = {"method": "turn/completed", "params": {
    "threadId": THREAD, "turn": {"id": "t", "status": "completed"},
}}


def test_silent_resume_starts_exact_receipt_without_new_input(monkeypatch):
    proc = rpc(*resumed(monkeypatch), {"id": 7, "result": {"turn": {"id": "t"}}}, START, DONE)
    assert run(monkeypatch, proc) == "completed"
    sent = messages(proc)
    assert sent[-1] == {"id": 7, "method": "thread/queue/start",
                        "params": {"threadId": THREAD, "queuedSubmissionId": RECEIPT}}
    assert [m["method"] for m in sent].count("thread/queue/start") == 1
    assert "turn/start" not in str(sent) and queue.NOTICE not in str(sent)


@pytest.mark.parametrize("items", [
    [ITEM, dict(ITEM, id="user")], [dict(ITEM, id="another-id")],
    [dict(ITEM, input=[{"type": "text", "text": "changed"}])],
])
def test_mixed_or_edited_after_resume_never_starts(monkeypatch, items):
    proc = rpc(*resumed(monkeypatch, items=items))
    assert run(monkeypatch, proc) in ("mixed queue", "receipt mismatch")
    assert messages(proc)[-1]["method"] == "thread/queue/list"


def test_ack_during_resume_prevents_start(monkeypatch):
    proc = rpc(*resumed(monkeypatch))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    pending = Mock(side_effect=[True, False])
    assert asyncio.run(codex_resume.resume_pending(
        "/test/bin/codex", {}, THREAD, RECEIPT, queue.NOTICE, pending,
    )) == "no longer pending"
    assert messages(proc)[-1]["method"] == "thread/queue/list"


@pytest.mark.parametrize("race", ["active", "drained", "event", "declined"])
def test_auto_start_races_never_abandon_live_turn(monkeypatch, race):
    replies = resumed(monkeypatch, items=[] if race == "drained" else None)
    if race == "active":
        replies = resumed(monkeypatch, status="active")[:-1]
    if race == "event":
        replies.insert(-1, START)
    if race == "declined":
        replies.append({"id": 7, "error": {"message": "queued submission not found"}})
    if race != "event":
        replies.append(START)
    proc = rpc(*replies, DONE)
    assert run(monkeypatch, proc) == "completed"
    assert [m["method"] for m in messages(proc)].count("thread/queue/start") == int(race == "declined")


@pytest.mark.parametrize("reject", [False, True])
def test_interrupt_on_same_stdio_while_resume_rpc_in_flight(monkeypatch, reject):
    proc = rpc()
    inbox = asyncio.Queue()
    proc.stdout.readline = inbox.get
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    started, sent = asyncio.Event(), asyncio.Event()

    def put(*items):
        for item in items:
            inbox.put_nowait(json.dumps(item).encode() + b"\n")

    def wrote(raw):
        if json.loads(raw).get("method") == "turn/interrupt":
            sent.set()

    proc.stdin.write.side_effect = wrote
    sessions = []

    def capture(session):
        sessions.append(session)
        started.set()

    async def scenario():
        put(*ready(), dict(START, params=dict(START["params"], threadId="other")), START)
        run = asyncio.create_task(codex_resume.resume_pending(
            "/test/codex", {}, THREAD, RECEIPT, queue.NOTICE, lambda: True, capture,
        ))
        await started.wait()
        session, = sessions
        assert not await session.interrupt("old")
        task = asyncio.create_task(session.interrupt("t"))
        await sent.wait()
        assert messages(proc)[-1] == {"id": 5, "method": "turn/interrupt",
                                      "params": {"threadId": THREAD, "turnId": "t"}}
        if reject:
            put({"id": 5, "error": {"message": "declined"}})
            assert not await task and not run.done()
            put({"id": 4, "result": {}}, DONE)
            assert await run == "completed"
        else:
            put({"id": 5, "result": {}}, dict(DONE, params=dict(DONE["params"], threadId="other")))
            await asyncio.sleep(0)
            assert not task.done() and not run.done()
            put({"id": 4, "result": {}}, dict(DONE, params={
                "threadId": THREAD, "turn": {"id": "t", "status": "interrupted"},
            }))
            assert await task and await run == "interrupted"
        assert not await session.interrupt("t")
        proc.kill.assert_not_called()
        proc.communicate.assert_awaited_once()

    async def bounded():
        await asyncio.wait_for(scenario(), timeout=3)

    asyncio.run(bounded())
