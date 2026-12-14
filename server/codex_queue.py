"""Direct, post-commit Codex notifications for the single-process chatroom server."""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db

_log = logging.getLogger(__name__)
_thread_id = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_locks: dict[str, threading.Lock] = {}
# Do not copy any room-controlled data into a native user turn.
NOTICE = "【聊天室】有人 @ 你了，看看未读吧。"


def _queue(conv_id: str, notice: str = NOTICE) -> bool:
    binary = os.environ.get("CHATROOM_CODEX_BIN") or shutil.which("codex")
    if not binary or not Path(binary).is_absolute():
        _log.error("Codex CLI unavailable: configure an absolute CHATROOM_CODEX_BIN")
        return False
    # The npm shim needs node next to codex even in a minimal service PATH.
    env = os.environ.copy()
    env["PATH"] = str(Path(binary).parent) + os.pathsep + env.get("PATH", os.defpath)
    result = subprocess.run(
        [binary, "queue", "--thread", conv_id, "--message", notice],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=env, timeout=12, check=False,
    )
    if result.returncode:
        _log.warning("Codex queue failed for %s (exit %s)", conv_id, result.returncode)
        return False
    return True


def queue_alarm(conv_id: str) -> bool:
    """A one-shot native handoff, not part of pending-mention recovery."""
    if not _thread_id.fullmatch(conv_id):
        return False
    try:
        return _queue(conv_id, "【聊天室】闹钟响了，看看未读吧。")
    except (OSError, subprocess.SubprocessError):
        return False


def _deliver(conv_id: str) -> None:
    with db.db_session() as conn:
        rows = conn.execute(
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

    # One outstanding reminder covers every room. ACK will flush mentions arriving
    # after unread. An abandoned reminder must not suppress new mentions forever.
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=10)
    batch = []
    for row in rows:
        if not row["delivered_at"]:
            batch.append((row["room_id"], row["message_seq"]))
        else:
            sent = db.parse_iso(row["delivered_at"])
            if sent and sent.tzinfo and sent > cutoff:
                return
    if not batch or not _queue(conv_id):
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


def dispatch_codex(conv_ids: list[str] | None = None) -> None:
    """Call in a synchronous BackgroundTask after send/ack, or once at startup (None)."""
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
            return
    for conv_id in sorted(set(conv_ids)):
        # The CLI also accepts display names. Only address native thread UUIDs.
        if not _thread_id.fullmatch(conv_id):
            continue
        with _locks.setdefault(conv_id, threading.Lock()):
            try:
                _deliver(conv_id)
            except (OSError, subprocess.SubprocessError, sqlite3.Error) as exc:
                # Fail closed; a later event / restart can retry the pending row.
                _log.warning("Codex delivery for %s failed: %s", conv_id, type(exc).__name__)
