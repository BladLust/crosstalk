"""Direct, post-commit Codex notifications for the single-process chatroom server."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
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
RETRY_DELAYS = (240, 480)
COALESCE = 600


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
    attempts: int = 0
    due_at: float = 0

    def pending(self) -> bool:
        # A later, unrelated mention must not authorize an old wake.
        with db.db_session() as conn:
            current = conn.execute(
                "SELECT submission FROM codex_wakes WHERE thread_id=?", (self.thread,),
            ).fetchone()
        return bool(current and current["submission"] == self.submission
                    and self.matches(_pending(self.thread)))

    def matches(self, rows: list[sqlite3.Row]) -> bool:
        return any(r["delivered_at"] == self.sent_at
                   and (r["room_id"], r["message_seq"]) in self.batch for r in rows)

    def record(self, state: str, attempts: int, due_at: float | None = None) -> bool:
        # A late response from a former writer cannot overwrite a newer receipt.
        with db.db_session(write=True) as conn:
            return bool(conn.execute(
                """UPDATE codex_wakes SET state=?, attempts=?, due_at=?, updated_at=?
                   WHERE thread_id=? AND submission=?""",
                (state, attempts, due_at, time.time(), self.thread, self.submission),
            ).rowcount)


def _deliver(conv_id: str, *, startup: bool = False) -> Delivery | None:
    # New mentions remain undelivered until the old batch is ACKed, so an ACK
    # through the previous unread snapshot can't strand newer messages.
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=COALESCE)
    rows = _pending(conv_id)
    with db.db_session() as conn:
        wake = conn.execute("SELECT * FROM codex_wakes WHERE thread_id=?", (conv_id,)).fetchone()
    fresh = False
    batch = []
    for row in rows:
        if not row["delivered_at"]:
            batch.append((row["room_id"], row["message_seq"]))
        else:
            sent = db.parse_iso(row["delivered_at"])
            if sent and sent.tzinfo and sent > cutoff:
                fresh = True
    if wake:
        old = Delivery(conv_id, wake["submission"], frozenset(map(tuple, json.loads(wake["batch"]))),
                       wake["sent_at"], wake["attempts"], wake["due_at"] or 0)
        if old.matches(rows) and wake["state"] != "consumed":
            if old.due_at:
                return old
            # A later mention may re-check a stalled receipt, never enqueue
            # another copy on top of it. Restarts don't reset the retry budget.
            if not startup and batch and time.time() - wake["updated_at"] >= COALESCE:
                now = time.time()
                old.record("retry", 0, now)
                return Delivery(conv_id, old.submission, old.batch, old.sent_at, 0, now)
            return
    if not batch or fresh:
        return
    receipt = _queue(conv_id)
    if not receipt:
        return

    # No transaction spans CLI execution. Do not mark newer mentions or move any cursor.
    now = db.utc_now_iso()
    match = re.fullmatch(
        rf"Queued message ({_thread_id.pattern}) for thread {re.escape(conv_id)}\.",
        (getattr(receipt, "stdout", None) or "").strip(),
    )
    due = time.time() + WAKE_DELAY
    with db.db_session(write=True) as conn:
        conn.executemany(
            """UPDATE message_acks SET delivered_at = ?
               WHERE target_conv_id = ? AND room_id = ? AND message_seq = ?
                 AND status = 'pending' AND delivered_at IS NULL""",
            [(now, conv_id, room, seq) for room, seq in batch],
        )
        if match:
            conn.execute(
                """INSERT OR REPLACE INTO codex_wakes
                   (thread_id, submission, batch, sent_at, state, attempts, due_at, updated_at)
                   VALUES (?, ?, ?, ?, 'queued', 0, ?, ?)""",
                (conv_id, match[1], json.dumps(batch), now, due, time.time()),
            )
        else:
            conn.execute("DELETE FROM codex_wakes WHERE thread_id=?", (conv_id,))

    # A legacy boolean success or unknown CLI output still means "accepted".
    # Never retry the send or guess a submission ID.
    if not match:
        _log.warning("Codex enqueue accepted without a recognizable receipt; delayed wake skipped")
        return None
    return Delivery(conv_id, match[1], frozenset(batch), now, due_at=due)


def dispatch_codex(conv_ids: list[str] | None = None) -> list[Delivery]:
    """Return new or previously scheduled receipts after send/ack or on startup."""
    deliveries = []
    startup = conv_ids is None
    if startup:
        # Recover pending timers as well as unsent mentions, not completed attempts.
        try:
            with db.db_session() as conn:
                conv_ids = [row[0] for row in conn.execute(
                    """SELECT DISTINCT target_conv_id FROM message_acks
                       WHERE status = 'pending' AND delivered_at IS NULL
                       UNION SELECT thread_id FROM codex_wakes WHERE due_at IS NOT NULL"""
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
                delivery = _deliver(conv_id, startup=startup)
                if delivery:
                    deliveries.append(delivery)
            except (OSError, subprocess.SubprocessError, sqlite3.Error) as exc:
                # Fail closed; a later event / restart can retry the pending row.
                _log.warning("Codex delivery for %s failed: %s", conv_id, type(exc).__name__)
    return deliveries


class Wakeups:
    """One bounded recovery task per receipt, never polling or retrying alarms."""

    def __init__(self) -> None:
        self.tasks: set[asyncio.Task] = set()
        self.active: set[tuple[str, str]] = set()
        self.in_flight: dict[str, bool] = {}
        self.closed = False

    async def dispatch(self, conv_ids: list[str] | None = None) -> None:
        if self.closed:
            return
        if conv_ids is not None:
            # ACK can arrive *inside* a recovered turn. Its next reminder would
            # auto-start just as the temporary app-server is shutting down.
            for thread in conv_ids:
                if thread in self.in_flight:
                    self.in_flight[thread] = True
            conv_ids = [t for t in conv_ids if t not in self.in_flight]
            if not conv_ids:
                return
        for delivery in await asyncio.to_thread(dispatch_codex, conv_ids) or ():
            key = (delivery.thread, delivery.submission)
            if self.closed or key in self.active:
                continue
            self.active.add(key)
            task = asyncio.create_task(self._check(delivery))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
            task.add_done_callback(lambda _, k=key: self.active.discard(k))

    async def _resume(self, delivery: Delivery) -> str:
        self.in_flight[delivery.thread] = False
        try:
            if not await asyncio.to_thread(delivery.pending):
                return "no longer pending"
            binary, env = _cli()
            return await codex_resume.resume_pending(
                binary, env, delivery.thread, delivery.submission, NOTICE, delivery.pending,
            )
        finally:
            if self.in_flight.pop(delivery.thread):
                await self.dispatch([delivery.thread])

    async def _check(self, delivery: Delivery) -> None:
        attempt = delivery.attempts
        try:
            due = delivery.due_at
            for index in range(delivery.attempts, len(RETRY_DELAYS) + 1):
                await asyncio.sleep(max(0, due - time.time()))
                attempt = index + 1
                try:
                    outcome = await self._resume(delivery)
                except (OSError, EOFError) as exc:
                    outcome = type(exc).__name__
                    if index < len(RETRY_DELAYS):
                        due = time.time() + RETRY_DELAYS[index]
                        if not await asyncio.to_thread(delivery.record, "retry", attempt, due):
                            return
                        _log.warning("Codex delayed wake %s: %s; retry in %ds",
                                     delivery.thread, outcome, RETRY_DELAYS[index])
                        continue
                state = {
                    "consumed": "consumed", "completed": "consumed",
                    "mixed queue": "blocked", "receipt mismatch": "blocked",
                    "owned by another client": "busy", "already loaded": "busy",
                }.get(outcome, "stalled")
                if outcome == "no longer pending":
                    return
                await asyncio.to_thread(delivery.record, state, attempt)
                report = _log.info if state == "consumed" else _log.warning
                report("Codex delayed wake %s attempt %d: %s", delivery.thread, attempt, outcome)
                if outcome == "consumed":
                    # Only a newer, still undelivered mention can enqueue here.
                    await self.dispatch([delivery.thread])
                return
        except Exception as exc:
            # Never log payloads, subprocess output or thread metadata.
            _log.warning("Codex delayed wake %s failed: %s", delivery.thread, type(exc).__name__)
            await asyncio.to_thread(delivery.record, "stalled", attempt)

    async def close(self) -> None:
        self.closed = True
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
