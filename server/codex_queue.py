"""Direct, post-commit Codex notifications for the single-process chatroom server."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import codex_resume, db

_log = logging.getLogger(__name__)
_thread_id = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_locks: dict[str, threading.Lock] = {}
# Do not copy any room-controlled data into a native user turn.
NOTICE = "【聊天室】有人 @ 你了，看看未读吧。"
WAKE_DELAY = 180


def _cli() -> tuple[str, dict[str, str]]:
    binary = os.environ.get("CHATROOM_CODEX_BIN") or shutil.which("codex")
    if not binary or not Path(binary).is_absolute():
        raise FileNotFoundError("Configure an absolute CHATROOM_CODEX_BIN")
    # The npm shim needs node next to codex even in a minimal service PATH.
    env = os.environ.copy()
    env["PATH"] = str(Path(binary).parent) + os.pathsep + env.get("PATH", os.defpath)
    return binary, env


def _queue(conv_id: str, notice: str = NOTICE) -> subprocess.CompletedProcess | None:
    binary, env = _cli()
    result = subprocess.run(
        [binary, "queue", "--thread", conv_id, "--message", notice],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace",
        env=env, timeout=12, check=False,
    )
    if result.returncode:
        _log.warning("Codex queue failed for %s (exit %s)", conv_id, result.returncode)
        return None
    return result


def queue_alarm(conv_id: str) -> bool:
    """A one-shot native handoff, not part of pending-mention recovery."""
    if not _thread_id.fullmatch(conv_id):
        return False
    try:
        return bool(_queue(conv_id, "【聊天室】闹钟响了，看看未读吧。"))
    except (OSError, subprocess.SubprocessError):
        return False


def _pending(conv_id: str) -> list[sqlite3.Row]:
    with db.db_session() as conn:
        return conn.execute(
            """
            SELECT ma.room_id, ma.message_seq, ma.delivered_at
            FROM message_acks ma
            JOIN agents a ON a.conv_id = ma.target_conv_id
            JOIN room_members rm ON rm.room_id = ma.room_id AND rm.conv_id = a.conv_id
            JOIN rooms r ON r.id = ma.room_id
            WHERE a.conv_id = ? AND a.platform = 'codex' AND a.host_id = 'local'
              AND r.archived = 0 AND ma.status = 'pending'
              AND NOT EXISTS (
                  SELECT 1 FROM messages m WHERE m.room_id=ma.room_id AND m.seq=ma.message_seq
                  AND m.sender_role='agent' AND m.sender_conv_id IS NULL AND m.sender_handle='System'
              )
            """,
            (conv_id,),
        ).fetchall()


@dataclass(frozen=True)
class Delivery:
    thread: str
    submission: str
    batch: frozenset[tuple[int, int]]
    sent_at: str

    def pending(self) -> bool:
        # A later, unrelated mention must not authorize an old wake.
        return any(
            r["delivered_at"] == self.sent_at and (r["room_id"], r["message_seq"]) in self.batch
            for r in _pending(self.thread)
        )


def _deliver(conv_id: str) -> Delivery | None:
    # One outstanding reminder covers every room. ACK will flush mentions arriving
    # after unread. An abandoned reminder must not suppress new mentions forever.
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=10)
    batch = []
    for row in _pending(conv_id):
        if not row["delivered_at"]:
            batch.append((row["room_id"], row["message_seq"]))
        else:
            sent = db.parse_iso(row["delivered_at"])
            if sent and sent.tzinfo and sent > cutoff:
                return
    if not batch:
        return
    receipt = _queue(conv_id)
    if not receipt:
        return

    # No transaction spans CLI execution. Do not mark newer mentions or move any cursor.
    now = db.utc_now_iso()
    with db.db_session(write=True) as conn:
        conn.executemany(
            """UPDATE message_acks SET delivered_at = ?
               WHERE target_conv_id = ? AND room_id = ? AND message_seq = ?
                 AND status = 'pending' AND delivered_at IS NULL""",
            [(now, conv_id, room, seq) for room, seq in batch],
        )

    # A legacy boolean success or unknown CLI output still means "accepted".
    # Never retry the send or guess a submission ID.
    match = re.fullmatch(
        rf"Queued message ({_thread_id.pattern}) for thread {re.escape(conv_id)}\.",
        (getattr(receipt, "stdout", None) or "").strip(),
    )
    if not match:
        _log.warning("Codex enqueue accepted without a recognizable receipt; delayed wake skipped")
        return None
    return Delivery(conv_id, match[1], frozenset(batch), now)


def dispatch_codex(conv_ids: list[str] | None = None) -> list[Delivery]:
    """Return receipts for newly enqueued mentions after send/ack or on startup."""
    deliveries = []
    if conv_ids is None:
        # Startup recovery: only previously missed mentions, never all joined threads.
        try:
            with db.db_session() as conn:
                conv_ids = [row[0] for row in conn.execute(
                    """SELECT DISTINCT target_conv_id FROM message_acks
                       WHERE status = 'pending' AND delivered_at IS NULL"""
                )]
        except sqlite3.Error as exc:
            _log.warning("Codex startup recovery failed: %s", type(exc).__name__)
            return []
    for conv_id in sorted(set(conv_ids)):
        # The CLI also accepts display names. Only address native thread UUIDs.
        if not _thread_id.fullmatch(conv_id):
            continue
        with _locks.setdefault(conv_id, threading.Lock()):
            try:
                delivery = _deliver(conv_id)
                if delivery:
                    deliveries.append(delivery)
            except (OSError, subprocess.SubprocessError, sqlite3.Error) as exc:
                # Fail closed; a later event / restart can retry the pending row.
                _log.warning("Codex delivery for %s failed: %s", conv_id, type(exc).__name__)
    return deliveries


class Wakeups:
    """One deferred check per accepted mention batch; no polling or alarm retries."""

    def __init__(self) -> None:
        self.tasks: set[asyncio.Task] = set()

    async def dispatch(self, conv_ids: list[str] | None = None) -> None:
        for delivery in await asyncio.to_thread(dispatch_codex, conv_ids) or ():
            task = asyncio.create_task(self._check(delivery))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def _check(self, delivery: Delivery) -> None:
        try:
            await asyncio.sleep(WAKE_DELAY)
            if not await asyncio.to_thread(delivery.pending):
                return
            binary, env = _cli()
            outcome = await codex_resume.resume_pending(
                binary, env, delivery.thread, delivery.submission, NOTICE, delivery.pending,
            )
            report = _log.warning if outcome in ("failed", "interrupted") else _log.info
            report("Codex delayed wake %s: %s", delivery.thread, outcome)
        except Exception as exc:
            # Never log payloads, subprocess output or thread metadata.
            _log.warning("Codex delayed wake %s failed: %s", delivery.thread, type(exc).__name__)

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
