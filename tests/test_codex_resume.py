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
