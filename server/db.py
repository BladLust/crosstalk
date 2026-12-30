from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from . import config

DB_LOCK = threading.RLock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def get_db_path() -> Path:
    return config.DB_PATH


def _connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


@contextmanager
def db_session(
    write: bool = False,
    db_path: Path | None = None,
    on_commit: Callable[[], None] | None = None,
) -> Iterator[sqlite3.Connection]:
    if write:
        with DB_LOCK:
            conn = _connect(db_path)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
            if on_commit is not None:
                on_commit()
    else:
        conn = _connect(db_path)
        try:
            yield conn
        finally:
            conn.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS auth_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS webauthn_credentials (
    credential_id TEXT PRIMARY KEY,
    public_key BLOB NOT NULL,
    sign_count INTEGER NOT NULL DEFAULT 0,
    label TEXT NOT NULL DEFAULT 'Mac Touch ID',
    transports_json TEXT NOT NULL DEFAULT '["internal"]',
    created_at TEXT NOT NULL,
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE COLLATE NOCASE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    collab_dir TEXT NOT NULL,
    board_max_chars INTEGER NOT NULL DEFAULT 600,
    created_at TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS agents (
    conv_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL DEFAULT 'other',
    platform_session_ref TEXT,
    host_id TEXT NOT NULL DEFAULT 'local',
    codex_mode TEXT NOT NULL DEFAULT 'background',
    default_handle TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'idle',
    status_updated_at TEXT NOT NULL,
    heartbeat_at TEXT,
    context_used_tokens INTEGER,
    context_limit_tokens INTEGER,
    context_remaining_pct REAL,
    context_model TEXT,
    context_updated_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS room_members (
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    conv_id TEXT NOT NULL REFERENCES agents(conv_id) ON DELETE CASCADE ON UPDATE CASCADE,
    handle TEXT NOT NULL,
    last_read_seq INTEGER NOT NULL DEFAULT 0,
    include_in_all INTEGER NOT NULL DEFAULT 1,
    joined_at TEXT NOT NULL,
    PRIMARY KEY (room_id, conv_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_room_members_handle
    ON room_members(room_id, handle COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('text', 'media')),
    sender_role TEXT NOT NULL CHECK (sender_role IN ('human', 'agent')),
    sender_conv_id TEXT,
    sender_handle TEXT NOT NULL,
    text_body TEXT,
    file_refs_json TEXT NOT NULL DEFAULT '[]',
    media_items_json TEXT NOT NULL DEFAULT '[]',
    mentions_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE(room_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_messages_room_seq ON messages(room_id, seq);

CREATE TABLE IF NOT EXISTS message_acks (
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    message_seq INTEGER NOT NULL,
    target_conv_id TEXT NOT NULL REFERENCES agents(conv_id) ON DELETE CASCADE ON UPDATE CASCADE,
    target_handle TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'acked')),
    delivered_at TEXT,
    acked_at TEXT,
    PRIMARY KEY (room_id, message_seq, target_conv_id)
);

CREATE INDEX IF NOT EXISTS idx_message_acks_target_status
    ON message_acks(target_conv_id, status);

-- One latest native receipt per Codex thread. A receipt cannot follow a rebind.
CREATE TABLE IF NOT EXISTS codex_wakes (
    thread_id TEXT PRIMARY KEY,
    submission TEXT NOT NULL,
    batch TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    due_at REAL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS alarms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    creator TEXT NOT NULL REFERENCES agents(conv_id) ON UPDATE CASCADE,
    target TEXT NOT NULL REFERENCES agents(conv_id) ON UPDATE CASCADE,
    message TEXT NOT NULL,
    name TEXT,
    next_at REAL,
    period INTEGER,
    remaining INTEGER,
    state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','done','cancelled'))
);
CREATE INDEX IF NOT EXISTS alarm_clock ON alarms(state,next_at);
CREATE INDEX IF NOT EXISTS alarm_signal ON alarms(room_id,name,state);

CREATE TABLE IF NOT EXISTS alarm_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alarm_id INTEGER NOT NULL REFERENCES alarms(id),
    due_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'sending' CHECK(state IN ('sending','sent','missed')),
    reason TEXT,
    UNIQUE(alarm_id,due_at)
);

CREATE TABLE IF NOT EXISTS alarm_signals (
    room_id INTEGER NOT NULL REFERENCES rooms(id),
    name TEXT NOT NULL,
    event_id TEXT NOT NULL,
    PRIMARY KEY(room_id,name,event_id)
);

CREATE TABLE IF NOT EXISTS human_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    message_seq INTEGER NOT NULL,
    sender_handle TEXT NOT NULL,
    preview TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'mention',
    created_at TEXT NOT NULL,
    dismissed_at TEXT
);

CREATE TABLE IF NOT EXISTS board_items (
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    label TEXT NOT NULL,
    value TEXT NOT NULL,
    icon TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (room_id, key)
);

CREATE TABLE IF NOT EXISTS removed_member_notices (
    room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    room_slug TEXT NOT NULL,
    conv_id TEXT NOT NULL REFERENCES agents(conv_id) ON DELETE CASCADE ON UPDATE CASCADE,
    handle TEXT NOT NULL,
    removed_at TEXT NOT NULL,
    notified_at TEXT,
    PRIMARY KEY (room_id, conv_id)
);

CREATE INDEX IF NOT EXISTS idx_removed_member_notices_conv
    ON removed_member_notices(conv_id);
"""


_AGENT_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("codex_mode", "TEXT NOT NULL DEFAULT 'background'"),
    ("context_used_tokens", "INTEGER"),
    ("context_limit_tokens", "INTEGER"),
    ("context_remaining_pct", "REAL"),
    ("context_model", "TEXT"),
    ("context_updated_at", "TEXT"),
)


def _ensure_agent_columns(conn: sqlite3.Connection) -> None:
    existing = {str(r["name"]) for r in conn.execute("PRAGMA table_info(agents)").fetchall()}
    for col_name, col_type in _AGENT_MIGRATIONS:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE agents ADD COLUMN {col_name} {col_type}")


def _ensure_human_alert_columns(conn: sqlite3.Connection) -> None:
    existing = {str(r["name"]) for r in conn.execute("PRAGMA table_info(human_alerts)").fetchall()}
    if "kind" not in existing:
        conn.execute("ALTER TABLE human_alerts ADD COLUMN kind TEXT NOT NULL DEFAULT 'mention'")


def _ensure_room_member_columns(conn: sqlite3.Connection) -> None:
    existing = {str(r["name"]) for r in conn.execute("PRAGMA table_info(room_members)").fetchall()}
    if "include_in_all" not in existing:
        conn.execute("ALTER TABLE room_members ADD COLUMN include_in_all INTEGER NOT NULL DEFAULT 1")


def init_db(db_path: Path | None = None) -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.ROOMS_DIR.mkdir(parents=True, exist_ok=True)
    with db_session(write=True, db_path=db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_agent_columns(conn)
        _ensure_human_alert_columns(conn)
        _ensure_room_member_columns(conn)
        # Seed default room only on a brand-new empty database
        count_row = conn.execute("SELECT COUNT(*) AS c FROM rooms").fetchone()
        if int(count_row["c"]) == 0:
            room_dir = config.ensure_room_workspace(
                config.DEFAULT_ROOM_SLUG,
                title=config.DEFAULT_ROOM_TITLE,
                description=config.DEFAULT_ROOM_DESC,
            )
            conn.execute(
                """
                INSERT INTO rooms (slug, title, description, collab_dir, board_max_chars, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    config.DEFAULT_ROOM_SLUG,
                    config.DEFAULT_ROOM_TITLE,
                    config.DEFAULT_ROOM_DESC,
                    str(room_dir),
                    config.DEFAULT_BOARD_MAX_CHARS,
                    utc_now_iso(),
                ),
            )
        else:
            for r in conn.execute("SELECT slug, title, description FROM rooms WHERE archived = 0").fetchall():
                config.ensure_room_workspace(r["slug"], title=r["title"], description=r["description"])


def get_room_by_slug(conn: sqlite3.Connection, slug: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM rooms WHERE slug = ? COLLATE NOCASE",
        (slug,),
    ).fetchone()


def resolve_default_room_slug(conn: sqlite3.Connection) -> str | None:
    """Return the earliest unarchived room slug (matching GET /api/rooms ordering)."""
    row = conn.execute(
        "SELECT slug FROM rooms WHERE archived = 0 ORDER BY id ASC LIMIT 1"
    ).fetchone()
    return str(row["slug"]) if row is not None else None


def serialize_message(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    acks_rows = conn.execute(
        """
        SELECT target_conv_id, target_handle, status, delivered_at, acked_at
        FROM message_acks
        WHERE room_id = ? AND message_seq = ?
        ORDER BY target_handle COLLATE NOCASE
        """,
        (row["room_id"], row["seq"]),
    ).fetchall()
    file_refs = json.loads(row["file_refs_json"] or "[]")
    for fr in file_refs:
        if isinstance(fr, dict) and "path" in fr:
            fr["protected"] = config.is_sensitive_path(str(fr["path"]))
    return {
        "id": row["id"],
        "room_id": row["room_id"],
        "seq": row["seq"],
        "kind": row["kind"],
        "sender_role": row["sender_role"],
        "verified_human": row["sender_role"] == "human",
        "sender_conv_id": row["sender_conv_id"],
        "sender_handle": row["sender_handle"],
        "text_body": row["text_body"],
        "file_refs": file_refs,
        "media_items": json.loads(row["media_items_json"] or "[]"),
        "mentions": json.loads(row["mentions_json"] or "{}"),
        "acks": [dict(a) for a in acks_rows],
        "created_at": row["created_at"],
    }


def serialize_board(conn: sqlite3.Connection, room_row: sqlite3.Row) -> dict:
    items = conn.execute(
        """
        SELECT key, label, value, icon, sort_order, updated_by, updated_at
        FROM board_items
        WHERE room_id = ?
        ORDER BY sort_order ASC, updated_at ASC
        """,
        (room_row["id"],),
    ).fetchall()
    item_list = [dict(r) for r in items]
    used_chars = sum(len(i["label"]) + len(i["value"]) for i in item_list)
    return {
        "room": room_row["slug"],
        "max_chars": room_row["board_max_chars"],
        "used_chars": used_chars,
        "items": item_list,
    }


def format_removed_notice(room_slugs: list[str]) -> str:
    unique: list[str] = []
    seen: set[str] = set()
    for s in room_slugs:
        clean = str(s).strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            unique.append(clean)
    rooms_text = ", ".join(f"#{s}" for s in unique) if unique else "the room"
    return (
        f"You have been removed from {rooms_text}. "
        "Do not reconnect or rejoin unless explicitly prompted by the user."
    )


def record_removed_member_notice(
    conn: sqlite3.Connection,
    room_id: int,
    room_slug: str,
    conv_id: str,
    handle: str,
    removed_at: str | None = None,
) -> None:
    ts = removed_at or utc_now_iso()
    conn.execute(
        """
        INSERT INTO removed_member_notices (room_id, room_slug, conv_id, handle, removed_at, notified_at)
        VALUES (?, ?, ?, ?, ?, NULL)
        ON CONFLICT(room_id, conv_id) DO UPDATE SET
            room_slug = excluded.room_slug,
            handle = excluded.handle,
            removed_at = excluded.removed_at,
            notified_at = NULL
        """,
        (room_id, room_slug, conv_id, handle, ts),
    )


def clear_removed_member_notice(conn: sqlite3.Connection, room_id: int, conv_id: str) -> None:
    conn.execute(
        "DELETE FROM removed_member_notices WHERE room_id = ? AND conv_id = ?",
        (room_id, conv_id),
    )


def check_room_removed(
    room_id: int,
    conv_id: str | None,
    *,
    mark_notified: bool = True,
) -> str | None:
    """Return a removal notice if conv_id was removed from room_id (and is not currently a member)."""
    cid = (conv_id or "").strip()
    if not cid:
        return None
    with db_session() as conn:
        member = conn.execute(
            "SELECT 1 FROM room_members WHERE room_id = ? AND conv_id = ?",
            (room_id, cid),
        ).fetchone()
        if member is not None:
            return None
        row = conn.execute(
            """
            SELECT COALESCE(r.slug, n.room_slug) AS slug, n.notified_at
            FROM removed_member_notices n
            LEFT JOIN rooms r ON r.id = n.room_id
            WHERE n.room_id = ? AND n.conv_id = ?
            """,
            (room_id, cid),
        ).fetchone()
    if row is None:
        return None
    slug = str(row["slug"])
    if mark_notified and row["notified_at"] is None:
        with db_session(write=True) as conn:
            conn.execute(
                """
                UPDATE removed_member_notices
                SET notified_at = ?
                WHERE room_id = ? AND conv_id = ? AND notified_at IS NULL
                """,
                (utc_now_iso(), room_id, cid),
            )
    return format_removed_notice([slug])


def check_room_slug_removed(
    slug: str,
    conv_id: str | None,
    *,
    mark_notified: bool = True,
) -> str | None:
    cid = (conv_id or "").strip()
    if not cid:
        return None
    with db_session() as conn:
        room_row = get_room_by_slug(conn, slug)
        if room_row is None:
            return None
        room_id = int(room_row["id"])
    return check_room_removed(room_id, cid, mark_notified=mark_notified)


def consume_agent_removal_notices(
    conv_id: str | None,
    *,
    consume: bool = True,
    include_notified_if_no_rooms: bool = True,
) -> tuple[list[str], str | None]:
    """Return (room_slugs, notice) for an agent removed from one or more rooms.

    - Unnotified removals are returned once (and marked notified_at when consume=True).
    - If the agent has no active rooms left and include_notified_if_no_rooms=True,
      previous removals continue to be reported so the agent never gets generic
      "please join" prompts or hangs indefinitely on watch.
    """
    cid = (conv_id or "").strip()
    if not cid:
        return [], None
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT n.room_id, COALESCE(r.slug, n.room_slug) AS slug, n.notified_at
            FROM removed_member_notices n
            LEFT JOIN rooms r ON r.id = n.room_id
            WHERE n.conv_id = ?
            ORDER BY n.removed_at ASC, n.room_id ASC
            """,
            (cid,),
        ).fetchall()
        if not rows:
            return [], None
        unnotified = [r for r in rows if r["notified_at"] is None]
        if unnotified:
            target_slugs = [str(r["slug"]) for r in unnotified]
        elif include_notified_if_no_rooms:
            has_active = conn.execute(
                """
                SELECT 1
                FROM room_members rm
                JOIN rooms r ON r.id = rm.room_id
                WHERE rm.conv_id = ? AND r.archived = 0
                LIMIT 1
                """,
                (cid,),
            ).fetchone()
            if has_active is not None:
                return [], None
            target_slugs = [str(r["slug"]) for r in rows]
        else:
            return [], None

    if unnotified and consume:
        with db_session(write=True) as conn:
            conn.execute(
                """
                UPDATE removed_member_notices
                SET notified_at = ?
                WHERE conv_id = ? AND notified_at IS NULL
                """,
                (utc_now_iso(), cid),
            )
    return target_slugs, format_removed_notice(target_slugs)


def attach_removed_notice(
    payload: dict,
    conv_id: str | None,
    *,
    consume: bool = True,
    include_notified_if_no_rooms: bool = True,
) -> dict:
    rooms, notice = consume_agent_removal_notices(
        conv_id,
        consume=consume,
        include_notified_if_no_rooms=include_notified_if_no_rooms,
    )
    if notice:
        payload["removed_rooms"] = rooms
        payload["removed_notice"] = notice
    return payload
