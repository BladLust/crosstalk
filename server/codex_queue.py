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
from collections.abc import Callable
from dataclasses import dataclass, field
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
INTERRUPT_TIMEOUT = 15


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


def _mode(conn: sqlite3.Connection, thread: str) -> str | None:
    row = conn.execute(
        "SELECT codex_mode FROM agents WHERE conv_id=? AND platform='codex' AND host_id='local'",
        (thread,),
    ).fetchone()
    return row[0] if row else None


def _set_mode(thread: str, mode: str) -> bool:
    with db.db_session(write=True) as conn:
        old = _mode(conn, thread)
        if not old or not _thread_id.fullmatch(thread) or mode not in ("background", "desktop"):
            raise ValueError("Expected a local Codex thread and mode background or desktop")
        if old == mode:
            return False
        conn.execute("UPDATE agents SET codex_mode=? WHERE conv_id=?", (mode, thread))
        # Keep the original receipt. An explicit return to background gives a
        # pending entry a fresh check, never another copy of the reminder.
        due = time.time() if mode == "background" else None
        conn.execute(
            """UPDATE codex_wakes SET due_at=?, attempts=0, state='queued', updated_at=?
               WHERE thread_id=? AND state!='consumed'""", (due, time.time(), thread),
        )
        return True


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
        if not self.matches(_pending(self.thread)):
            return False
        with db.db_session() as conn:
            return conn.execute(
                """SELECT 1 FROM codex_wakes w JOIN agents a ON a.conv_id=w.thread_id
                   WHERE w.thread_id=? AND w.submission=? AND w.state!='consumed'
                   AND a.codex_mode='background' AND a.host_id='local' AND a.platform='codex'""",
                (self.thread, self.submission),
            ).fetchone() is not None

    def matches(self, rows: list[sqlite3.Row]) -> bool:
        return any(r["delivered_at"] == self.sent_at
                   and (r["room_id"], r["message_seq"]) in self.batch for r in rows)

    def record(self, state: str, attempts: int, due_at: float | None = None) -> bool:
        # A late response from a former writer cannot overwrite a newer receipt.
        with db.db_session(write=True) as conn:
            if due_at is not None and _mode(conn, self.thread) != "background":
                return False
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
        background = _mode(conn, conv_id) == "background"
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
            if not background:
                return None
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
    with db.db_session(write=True) as conn:
        # A mode change may have committed while the CLI was enqueueing.
        due = time.time() + WAKE_DELAY if _mode(conn, conv_id) == "background" else None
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
    if due is not None:
        return Delivery(conv_id, match[1], frozenset(batch), now, due_at=due)
    return None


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


@dataclass
class _Writer:
    started_at: str = field(default_factory=db.utc_now_iso)
    session: codex_resume._Session | None = None
    released: asyncio.Event = field(default_factory=asyncio.Event)
    interrupting: bool = False
    redispatch: bool = False


class Wakeups:
    """One bounded recovery task per receipt, never polling or retrying alarms."""

    def __init__(self, on_state_change: Callable[[str], None] | None = None) -> None:
        self.on_state_change = on_state_change
        self.active: dict[tuple[str, str], asyncio.Task] = {}
        self._writers: dict[str, _Writer] = {}
        self._mode_locks: dict[str, asyncio.Lock] = {}
        self.closed = False

    @property
    def tasks(self) -> set[asyncio.Task]:
        return set(self.active.values())

    def _notify(self, thread: str) -> None:
        if self.on_state_change:
            try:
                self.on_state_change(thread)
            except Exception as exc:
                _log.warning("Codex state callback failed: %s", type(exc).__name__)

    def get_control(self, conv_id: str) -> dict:
        with db.db_session() as conn:
            mode = _mode(conn, conv_id)
        writer = self._writers.get(conv_id)
        state = "idle"
        if writer:
            state = "running" if writer.session else "starting"
            if writer.interrupting:
                state = "interrupting"
        return {
            "mode": mode or "background", "runtime_state": state,
            "holds_lock": writer is not None,
            "turn_id": writer.session.turn if writer and writer.session else None,
            "started_at": writer.started_at if writer else None,
        }

    async def set_mode(self, conv_id: str, mode: str) -> dict:
        async with self._mode_locks.setdefault(conv_id, asyncio.Lock()):
            if await asyncio.to_thread(_set_mode, conv_id, mode):
                if mode == "desktop":
                    # Cancel timers, never the coroutine owning a live child.
                    for key, task in list(self.active.items()):
                        if key[0] == conv_id and conv_id not in self._writers:
                            self.active.pop(key)
                            task.cancel()
                self._notify(conv_id)
                if mode == "background":
                    await self.dispatch([conv_id])
        return self.get_control(conv_id)

    async def interrupt(self, conv_id: str, turn_id: str) -> dict:
        writer = self._writers.get(conv_id)
        session = writer.session if writer else None
        if not session or session.completed is not None or writer.interrupting:
            return {"ok": False, "reason": "not_running"}
        if not turn_id or session.thread != conv_id or session.turn != turn_id:
            return {"ok": False, "reason": "turn_mismatch"}
        await self.set_mode(conv_id, "desktop")
        # The request may have waited behind another mode change.
        if self._writers.get(conv_id) is not writer or session.completed is not None or writer.interrupting:
            return {"ok": False, "reason": "not_running"}
        writer.interrupting = True
        try:
            self._notify(conv_id)
            async with asyncio.timeout(INTERRUPT_TIMEOUT):
                if not await session.interrupt(turn_id):
                    return {"ok": False, "reason": "interrupt_failed"}
                await writer.released.wait()
            control = self.get_control(conv_id)
            if control["holds_lock"] or control["mode"] != "desktop":
                return {"ok": False, "reason": "interrupt_failed"}
            return {"ok": True, "control": control}
        except TimeoutError:
            return {"ok": False, "reason": "timeout"}
        except (OSError, EOFError):
            return {"ok": False, "reason": "interrupt_failed"}
        finally:
            if self._writers.get(conv_id) is writer:
                writer.interrupting = False
                self._notify(conv_id)

    async def dispatch(self, conv_ids: list[str] | None = None) -> None:
        if self.closed:
            return
        if conv_ids is not None:
            # An ACK can arrive inside a recovered turn. Don't let a new
            # reminder auto-start just as the temporary server is closing.
            for thread in conv_ids:
                if thread in self._writers:
                    self._writers[thread].redispatch = True
            conv_ids = [t for t in conv_ids if t not in self._writers]
            if not conv_ids:
                return
        for delivery in await asyncio.to_thread(dispatch_codex, conv_ids) or ():
            key = (delivery.thread, delivery.submission)
            if self.closed or key in self.active:
                continue
            # A CLI result can arrive after the user has paused this thread.
            with db.db_session() as conn:
                if _mode(conn, delivery.thread) != "background":
                    continue
            task = asyncio.create_task(self._check(delivery))
            self.active[key] = task
            task.add_done_callback(lambda t, k=key: self._forget(k, t))

    def _forget(self, key: tuple[str, str], task: asyncio.Task) -> None:
        # A quick desktop -> background switch may already have re-armed it.
        if self.active.get(key) is task:
            del self.active[key]

    async def _resume(self, delivery: Delivery) -> str:
        thread = delivery.thread
        if not await asyncio.to_thread(delivery.pending):
            return "no longer pending"
        if thread in self._writers:
            self._writers[thread].redispatch = True
            return "no longer pending"
        binary, env = _cli()
        writer = self._writers[thread] = _Writer()
        self._notify(thread)

        def started(session: codex_resume._Session) -> None:
            writer.session = session
            self._notify(thread)

        outcome = None
        try:
            outcome = await codex_resume.resume_pending(
                binary, env, thread, delivery.submission, NOTICE, delivery.pending, started,
            )
            return outcome
        finally:
            # resume_pending closes stdin AND reaps its process before returning.
            del self._writers[thread]
            writer.released.set()
            self._notify(thread)
            if writer.redispatch:
                if outcome == "no longer pending":
                    # Desktop stopped a handshake, but background may already
                    # have re-armed the same receipt while its child exited.
                    self._forget((thread, delivery.submission), asyncio.current_task())
                await self.dispatch([thread])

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
                    "interrupted": "consumed",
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
