from __future__ import annotations

import asyncio
import html
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import stat
import threading
import urllib.parse
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Iterable, Literal

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import alarms, auth, claude_mod, codex_queue, config, db, macos, mentions, quota, updates
from .events import broker

ROOM_SLUG_RE = config.ROOM_SLUG_RE
HANDLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
BOARD_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")
CODEX_UUID_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
MAX_CONTEXT_TOKENS = (1 << 63) - 1  # SQLite signed INT64 max
DEFAULT_UNREAD_LIMIT = 15


def _codex_desktop_url(conv_id: str) -> str | None:
    clean = (conv_id or "").strip()
    return f"codex://threads/{clean}" if CODEX_UUID_RE.fullmatch(clean) else None


def _attach_codex_control(item: dict[str, Any], wakeups: Any) -> dict[str, Any]:
    if (
        wakeups is not None
        and item.get("platform") == "codex"
        and item.get("host_id") == "local"
        and CODEX_UUID_RE.fullmatch(str(item.get("conv_id") or ""))
        and callable(getattr(wakeups, "get_control", None))
    ):
        try:
            item["codex_control"] = wakeups.get_control(str(item["conv_id"]))
        except Exception:
            pass
    return item


def _sanitize_json_value(val: Any) -> Any:
    if isinstance(val, float) and not math.isfinite(val):
        return str(val)
    if isinstance(val, dict):
        return {k: _sanitize_json_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_sanitize_json_value(v) for v in val]
    if isinstance(val, tuple):
        return [_sanitize_json_value(v) for v in val]
    return val


def _validate_handle(handle: str) -> str:
    h = handle.strip()
    if not HANDLE_RE.match(h):
        raise HTTPException(
            status_code=400,
            detail="Handle 必须以字母或数字开头，仅含字母/数字/_/-，长度 1-32",
        )
    if h.lower() in config.RESERVED_HANDLES:
        raise HTTPException(status_code=403, detail=f"保留名称不可用于 Agent: {h}")
    return h


def _validate_slug(slug: str) -> str:
    s = slug.strip()
    if not ROOM_SLUG_RE.match(s):
        raise HTTPException(
            status_code=400,
            detail="房间名必须以字母或数字开头，仅含字母/数字/_/-，长度 1-48",
        )
    return s


def _is_busy_stale(status: str, status_updated_at: str | None) -> bool:
    if status != "busy":
        return False
    dt = db.parse_iso(status_updated_at)
    if dt is None:
        return True
    age = (datetime.now(timezone.utc) - dt).total_seconds()
    return age >= config.STALE_BUSY_SECONDS


def _db_token_usage(row: Any) -> dict[str, Any] | None:
    keys = row.keys() if hasattr(row, "keys") else ()
    if "context_remaining_pct" not in keys:
        return None
    used = row["context_used_tokens"]
    limit = row["context_limit_tokens"]
    rem_pct = row["context_remaining_pct"]
    model = row["context_model"]
    updated_at = row["context_updated_at"]
    has_numeric = used is not None or limit is not None or rem_pct is not None
    if not has_numeric and not model:
        return None
    remaining_tokens = (
        max(0, int(limit) - int(used))
        if used is not None and limit is not None and int(limit) > 0
        else None
    )
    if rem_pct is None and remaining_tokens is not None and limit is not None and int(limit) > 0:
        rem_pct = round(max(0.0, min(100.0, (remaining_tokens / int(limit)) * 100.0)), 1)
    return {
        "used_tokens": int(used) if used is not None else None,
        "limit_tokens": int(limit) if limit is not None else None,
        "remaining_tokens": remaining_tokens,
        "remaining_pct": round(float(rem_pct), 1) if rem_pct is not None else None,
        "model": str(model) if model else None,
        "updated_at": updated_at,
        "source": "reported",
    }


def _enrich_agent_dict(item: dict[str, Any]) -> dict[str, Any]:
    """Attach live local Codex session context outside DB_LOCK / SQLite transactions.

    Only overrides auto-sampled local session context when the DB has a complete reported
    percentage (remaining_pct != None) whose timestamp is strictly newer.
    """
    if item.get("host_id") != "local":
        return item
    plat = str(item.get("platform") or "").strip().lower()
    conv_id = str(item.get("conv_id") or "")
    try:
        if plat == "codex":
            auto_usage = quota.lookup_codex_session_context(conv_id)
        elif plat in {"antigravity", "agy"}:
            auto_usage = quota.lookup_antigravity_session_context(conv_id)
        else:
            return item
    except Exception:
        auto_usage = None
    if auto_usage is None:
        return item

    db_usage = item.get("token_usage")
    has_complete_reported_pct = isinstance(db_usage, dict) and db_usage.get("remaining_pct") is not None
    reported_model = db_usage.get("model") if isinstance(db_usage, dict) else None
    if not has_complete_reported_pct:
        merged = dict(auto_usage)
        if reported_model:
            merged["model"] = reported_model
        item["token_usage"] = merged
        return item

    auto_dt = db.parse_iso(auto_usage.get("updated_at"))
    db_dt = db.parse_iso(db_usage.get("updated_at"))
    if auto_dt is not None and (db_dt is None or auto_dt >= db_dt):
        merged = dict(auto_usage)
        if reported_model:
            merged["model"] = reported_model
        item["token_usage"] = merged
    return item


def _enrich_members(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for m in members:
        _enrich_agent_dict(m)
    return members


def _agent_row_to_dict(row: Any) -> dict[str, Any]:
    """Serialize an agent DB row purely in memory (never performs disk I/O)."""
    status = row["status"]
    updated = row["status_updated_at"]
    return {
        "conv_id": row["conv_id"],
        "platform": row["platform"],
        "platform_session_ref": row["platform_session_ref"],
        "host_id": row["host_id"],
        "default_handle": row["default_handle"],
        "status": status,
        "status_updated_at": updated,
        "status_stale": _is_busy_stale(status, updated),
        "heartbeat_at": row["heartbeat_at"],
        "watch_online": broker.is_agent_watch_online(row["conv_id"]),
        "token_usage": _db_token_usage(row),
        "created_at": row["created_at"],
    }


def _room_members_payload(conn: Any, room_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT rm.handle, rm.last_read_seq, rm.include_in_all, rm.joined_at,
               w.state AS codex_wake,
               a.conv_id, a.platform, a.platform_session_ref, a.host_id,
               a.default_handle, a.status, a.status_updated_at, a.heartbeat_at,
               a.context_used_tokens, a.context_limit_tokens, a.context_remaining_pct,
               a.context_model, a.context_updated_at, a.created_at
        FROM room_members rm
        JOIN agents a ON a.conv_id = rm.conv_id
        LEFT JOIN codex_wakes w ON w.thread_id = a.conv_id
            AND a.platform = 'codex' AND a.host_id = 'local'
            AND EXISTS (SELECT 1 FROM message_acks ma
                        WHERE ma.target_conv_id = a.conv_id AND ma.room_id = rm.room_id
                          AND ma.status = 'pending' AND ma.delivered_at = w.sent_at)
        WHERE rm.room_id = ?
        ORDER BY rm.handle COLLATE NOCASE ASC
        """,
        (room_id,),
    ).fetchall()
    out = []
    for r in rows:
        item = _agent_row_to_dict(r)
        item["handle"] = r["handle"]
        item["last_read_seq"] = r["last_read_seq"]
        item["include_in_all"] = bool(r["include_in_all"])
        item["joined_at"] = r["joined_at"]
        if r["codex_wake"]:
            item["codex_wake"] = r["codex_wake"]
        out.append(item)
    return out


def _insert_message_tx(
    conn: Any,
    room_row: Any,
    kind: str,
    sender_role: str,
    sender_conv_id: str | None,
    sender_handle: str,
    text_body: str | None = None,
    explicit_files: list[str] | None = None,
    media_items: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None]:
    """
    Insert one message inside an open write transaction.
    Returns (serialized_msg, wake_targets, human_alert_or_None).
    """
    room_id = room_row["id"]
    now = db.utc_now_iso()

    if kind == "text":
        body = (text_body or "").strip()
        file_refs = mentions.extract_file_refs(body, explicit_files)
        if not body and not file_refs:
            raise HTTPException(status_code=400, detail="文字消息不能为空")
        if len(body) > config.MAX_MESSAGE_CHARS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"消息长度 {len(body)} 超出系统上限 {config.MAX_MESSAGE_CHARS} 字符；"
                    f"请将长内容写入 {room_row['collab_dir']} 下的 .md 或 .html 文件后在聊天中贴链接"
                ),
            )
        # Mention parsing only needs room member conv_id/handle/include_in_all; avoid touching local session files in write tx
        member_rows = conn.execute(
            "SELECT conv_id, handle, include_in_all FROM room_members WHERE room_id = ? ORDER BY handle COLLATE NOCASE ASC",
            (room_id,),
        ).fetchall()
        members = [
            {
                "conv_id": r["conv_id"],
                "handle": r["handle"],
                "include_in_all": bool(r["include_in_all"]),
            }
            for r in member_rows
        ]
        parsed_mentions = mentions.parse_mentions(body, members, sender_conv_id, sender_role)
        media_payload: list[dict[str, Any]] = []
    elif kind == "media":
        items = media_items or []
        if not items:
            raise HTTPException(status_code=400, detail="媒体消息至少需要 1 个图片或视频")
        body = None
        file_refs = []
        parsed_mentions = {
            "raw": [],
            "resolved": [],
            "is_all": False,
            "mentions_human": False,
            "targets": [],
        }
        media_payload = items
    else:
        raise HTTPException(status_code=400, detail=f"不支持的消息类型: {kind}")

    seq_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM messages WHERE room_id = ?",
        (room_id,),
    ).fetchone()
    seq = int(seq_row["next_seq"])

    conn.execute(
        """
        INSERT INTO messages
            (room_id, seq, kind, sender_role, sender_conv_id, sender_handle,
             text_body, file_refs_json, media_items_json, mentions_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            room_id,
            seq,
            kind,
            sender_role,
            sender_conv_id,
            sender_handle,
            body,
            json.dumps(file_refs, ensure_ascii=False),
            json.dumps(media_payload, ensure_ascii=False),
            json.dumps(parsed_mentions, ensure_ascii=False),
            now,
        ),
    )

    wake_targets: list[dict[str, Any]] = []
    for target in parsed_mentions.get("targets", []):
        conn.execute(
            """
            INSERT INTO message_acks
                (room_id, message_seq, target_conv_id, target_handle, status, delivered_at, acked_at)
            VALUES (?, ?, ?, ?, 'pending', NULL, NULL)
            """,
            (room_id, seq, target["conv_id"], target["handle"]),
        )
        wake_targets.append(
            {
                "conv_id": target["conv_id"],
                "handle": target["handle"],
            }
        )

    human_alert: dict[str, Any] | None = None
    if parsed_mentions.get("mentions_human") and config.human_mention_alerts_enabled():
        preview = (body or "").replace("\n", " ").strip()[:200]
        cur = conn.execute(
            """
            INSERT INTO human_alerts (room_id, message_seq, sender_handle, preview, kind, created_at, dismissed_at)
            VALUES (?, ?, ?, ?, 'mention', ?, NULL)
            """,
            (room_id, seq, sender_handle, preview, now),
        )
        human_alert = {
            "id": cur.lastrowid,
            "room": room_row["slug"],
            "room_id": room_id,
            "message_seq": seq,
            "sender_handle": sender_handle,
            "preview": preview,
            "kind": "mention",
            "created_at": now,
            "dismissed_at": None,
        }

    msg_row = conn.execute(
        "SELECT * FROM messages WHERE room_id = ? AND seq = ?",
        (room_id, seq),
    ).fetchone()
    serialized = db.serialize_message(conn, msg_row)
    serialized["room"] = room_row["slug"]
    return serialized, wake_targets, human_alert


def _query_agent_pending(
    conn: Any,
    conv_id: str,
    cooldown_seconds: int = config.DEFAULT_COOLDOWN_SECONDS,
) -> dict[str, Any]:
    agent_row = conn.execute("SELECT * FROM agents WHERE conv_id = ?", (conv_id,)).fetchone()
    if agent_row is None:
        return {"registered": False, "conv_id": conv_id, "items": []}

    now_dt = datetime.now(timezone.utc)
    rows = conn.execute(
        """
        SELECT ma.room_id, ma.message_seq, ma.delivered_at,
               r.slug AS room_slug, r.collab_dir,
               rm.handle, rm.last_read_seq,
               m.sender_handle, m.sender_role, m.text_body, m.created_at
        FROM message_acks ma
        JOIN rooms r ON r.id = ma.room_id
        JOIN room_members rm ON rm.room_id = ma.room_id AND rm.conv_id = ma.target_conv_id
        JOIN messages m ON m.room_id = ma.room_id AND m.seq = ma.message_seq
        WHERE ma.target_conv_id = ? AND ma.status = 'pending' AND r.archived = 0
          AND NOT (m.sender_role='agent' AND m.sender_conv_id IS NULL AND m.sender_handle='System')
        ORDER BY ma.room_id ASC, ma.message_seq ASC
        """,
        (conv_id,),
    ).fetchall()

    grouped: dict[str, dict[str, Any]] = {}
    for r in rows:
        if cooldown_seconds > 0 and r["delivered_at"]:
            deliv_dt = db.parse_iso(r["delivered_at"])
            if deliv_dt and (now_dt - deliv_dt).total_seconds() < cooldown_seconds:
                continue
        slug = r["room_slug"]
        if slug not in grouped:
            latest_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM messages WHERE room_id = ?",
                (r["room_id"],),
            ).fetchone()
            latest_seq = int(latest_row["m"])
            unread_count = max(0, latest_seq - int(r["last_read_seq"]))
            grouped[slug] = {
                "room": slug,
                "collab_dir": r["collab_dir"],
                "conv_id": conv_id,
                "platform": agent_row["platform"],
                "platform_session_ref": agent_row["platform_session_ref"],
                "host_id": agent_row["host_id"],
                "handle": r["handle"],
                "status": agent_row["status"],
                "status_updated_at": agent_row["status_updated_at"],
                "status_stale": _is_busy_stale(agent_row["status"], agent_row["status_updated_at"]),
                "watch_online": broker.is_agent_watch_online(conv_id),
                "last_read_seq": int(r["last_read_seq"]),
                "latest_seq": latest_seq,
                "unread_count": unread_count,
                "trigger_seqs": [],
                "latest_trigger_seq": 0,
                "triggers": [],
            }
        g = grouped[slug]
        seq = int(r["message_seq"])
        g["trigger_seqs"].append(seq)
        g["latest_trigger_seq"] = max(g["latest_trigger_seq"], seq)
        g["triggers"].append(
            {
                "seq": seq,
                "sender_handle": r["sender_handle"],
                "sender_role": r["sender_role"],
                "preview": (r["text_body"] or "")[:160],
                "created_at": r["created_at"],
            }
        )

    return {
        "registered": True,
        "agent": _agent_row_to_dict(agent_row),
        "items": list(grouped.values()),
    }


# ---- Pydantic Schemas ----


class SetupPasswordReq(BaseModel):
    password: str


class ChangePasswordReq(BaseModel):
    current_password: str
    new_password: str


class WebAuthnRegisterOptionsReq(BaseModel):
    password: str
    label: str = "Mac Touch ID"


class WebAuthnRegisterVerifyReq(BaseModel):
    challenge_id: str
    credential: dict[str, Any]


class WebAuthnDeleteReq(BaseModel):
    password: str


class CreateRoomReq(BaseModel):
    slug: str
    title: str | None = None
    description: str = ""
    board_max_chars: int = config.DEFAULT_BOARD_MAX_CHARS


class RenameRoomReq(BaseModel):
    new_slug: str
    title: str | None = None
    description: str | None = None


class JoinRoomReq(BaseModel):
    conv_id: str
    handle: str
    platform: str = "other"
    platform_session_ref: str | None = None
    host_id: str = "local"
    from_start: bool = False
    include_in_all: bool | None = None


class UpdateRoomMemberReq(BaseModel):
    include_in_all: bool


class LeaveRoomReq(BaseModel):
    conv_id: str


class KickMemberReq(BaseModel):
    conv_id: str | None = None
    handle: str | None = None


class RenameAgentReq(BaseModel):
    handle: str
    room: str | None = None


class RebindAgentReq(BaseModel):
    old_conv_id: str | None = None
    room: str | None = None
    handle: str | None = None
    new_conv_id: str
    platform_session_ref: str | None = None
    host_id: str | None = None


class AgentStatusReq(BaseModel):
    status: str
    heartbeat: bool = True
    host_id: str | None = None
    context_used_tokens: int | None = Field(default=None, ge=0, le=MAX_CONTEXT_TOKENS)
    context_limit_tokens: int | None = Field(default=None, gt=0, le=MAX_CONTEXT_TOKENS)
    context_remaining_pct: float | None = Field(
        default=None, ge=0.0, le=100.0, allow_inf_nan=False
    )
    context_model: str | None = Field(default=None, max_length=80)
    clear_context: bool = False


class CodexModeReq(BaseModel):
    mode: Literal["background", "desktop"]


class CodexInterruptReq(BaseModel):
    turn_id: str = Field(..., min_length=1, max_length=200)


class ClaudeModInstallReq(BaseModel):
    confirm: Literal[True]


class ClaudeQuotaBucketReq(BaseModel):
    window: str = Field(max_length=32)
    label: str | None = Field(default=None, max_length=80)
    used_pct: float = Field(ge=0.0, le=1000.0, allow_inf_nan=False)
    reset_time: str | None = Field(default=None, max_length=64)


class ClaudeQuotaReq(BaseModel):
    plan: str | None = Field(default=None, max_length=40)
    source: str = Field(default="reported", max_length=40)
    buckets: list[ClaudeQuotaBucketReq] = Field(max_length=12)


class AgentSendMessageReq(BaseModel):
    conv_id: str
    kind: str = "text"
    text_body: str | None = None
    file_refs: list[str] = Field(default_factory=list)
    media_paths: list[str] = Field(default_factory=list)


class HumanSendReq(BaseModel):
    auth: dict[str, Any]
    text_body: str | None = None
    file_refs: list[str] = Field(default_factory=list)
    media_paths: list[str] = Field(default_factory=list)


class ApplyUpdatesReq(BaseModel):
    auth: dict[str, Any]


class AckReq(BaseModel):
    conv_id: str
    up_to: int | None = None


class BoardSetReq(BaseModel):
    label: str
    value: str
    icon: str | None = None
    sort_order: int = 0
    updated_by: str = config.HUMAN_HANDLE
    conv_id: str | None = None


class FileActionReq(BaseModel):
    path: str


class MarkDeliveredReq(BaseModel):
    room: str
    conv_id: str
    up_to: int


class UpdateSettingsReq(BaseModel):
    human_mention_alerts_enabled: bool | None = None
    language: str | None = None


# ---- FastAPI App ----


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    broker.reset_shutdown()
    db.init_db()
    loop = asyncio.get_running_loop()
    scheduler = _app.state.alarms = alarms.Scheduler()
    runner = asyncio.create_task(scheduler.run())
    wakeups = _app.state.codex = codex_queue.Wakeups()

    def _publish_codex_state(conv_id: str) -> None:
        get_ctrl = getattr(wakeups, "get_control", None)
        if not callable(get_ctrl):
            return
        try:
            ctrl = get_ctrl(conv_id)
        except Exception:
            return

        def _emit() -> None:
            broker.publish_sse("codex_state", {"conv_id": conv_id, "codex_control": ctrl})

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _emit()
        elif not loop.is_closed():
            loop.call_soon_threadsafe(_emit)

    wakeups.on_state_change = _publish_codex_state
    startup = asyncio.create_task(wakeups.dispatch())
    try:
        yield
    finally:
        broker.begin_shutdown()
        await startup
        await wakeups.close()
        await scheduler.close()
        await runner


ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]", "::1", "testserver"}


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _validate_servable_file(raw_path: str) -> Path:
    """
    Restrict file read/open endpoints to:
      1) never inside sensitive credential/config directories (~/.ssh, ~/.claude, data/, etc.), AND
      2) either inside rooms/ collab tree, OR explicitly referenced in a chat message's file_refs/media_items.
    """
    p = Path(raw_path).expanduser().resolve()
    if config.is_sensitive_path(str(p)):
        raise HTTPException(status_code=403, detail="禁止通过聊天室接口访问受保护的系统或凭证目录")
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"文件不存在: {raw_path}")

    rooms_root = config.ROOMS_DIR.resolve()
    if _is_under(p, rooms_root):
        return p

    target_str = str(p)
    with db.db_session() as conn:
        rows = conn.execute(
            "SELECT file_refs_json, media_items_json FROM messages WHERE file_refs_json != '[]' OR media_items_json != '[]'"
        ).fetchall()
    for r in rows:
        for fr in json.loads(r["file_refs_json"] or "[]"):
            try:
                if str(Path(fr.get("path", "")).expanduser().resolve()) == target_str:
                    return p
            except Exception:
                continue
        for mi in json.loads(r["media_items_json"] or "[]"):
            try:
                if str(Path(mi.get("path", "")).expanduser().resolve()) == target_str:
                    return p
            except Exception:
                continue

    raise HTTPException(
        status_code=403,
        detail="仅允许访问 rooms/ 协作目录内或聊天消息中明确引用的文件",
    )


def create_app() -> FastAPI:
    app = FastAPI(title="Agent Chatroom", version="0.1.0", lifespan=lifespan)
    app.include_router(alarms.router)

    def _enrich_agent(item: dict[str, Any]) -> dict[str, Any]:
        _enrich_agent_dict(item)
        return _attach_codex_control(item, getattr(app.state, "codex", None))

    def _enrich_members(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
        wakeups = getattr(app.state, "codex", None)
        for m in members:
            _enrich_agent_dict(m)
            _attach_codex_control(m, wakeups)
        return members

    member_sse_lock = threading.Lock()
    room_member_sse_seq: dict[int, int] = {}
    room_member_sse_published: dict[int, int] = {}

    def _record_room_commits(room_ids: Iterable[int], out: dict[int, int]) -> None:
        """Advance per-room member snapshot sequence strictly after SQLite commit."""
        with member_sse_lock:
            for rid in room_ids:
                nxt = room_member_sse_seq.get(rid, 0) + 1
                room_member_sse_seq[rid] = nxt
                out[rid] = nxt

    def _refresh_watch_online(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for item in items:
            cid = item.get("conv_id")
            if cid is not None:
                item["watch_online"] = broker.is_agent_watch_online(str(cid))
        return items

    def _publish_room_members_sse(
        room_id: int,
        room_slug: str,
        members: list[dict[str, Any]],
        commit_seq: int,
    ) -> None:
        with member_sse_lock:
            if commit_seq < room_member_sse_seq.get(room_id, 0):
                return
            if commit_seq <= room_member_sse_published.get(room_id, 0):
                return
            room_member_sse_published[room_id] = commit_seq
            with broker.state_lock:
                _refresh_watch_online(members)
                broker.publish_sse("members_updated", {"room": room_slug, "members": members})

    def _publish_room_ack_sse(
        room_id: int,
        room_slug: str,
        conv_id: str,
        handle: str,
        last_read_seq: int,
        acked_seqs: list[int],
        members: list[dict[str, Any]],
        commit_seq: int,
    ) -> None:
        with member_sse_lock:
            is_fresh = (
                commit_seq >= room_member_sse_seq.get(room_id, 0)
                and commit_seq > room_member_sse_published.get(room_id, 0)
            )
            if is_fresh:
                room_member_sse_published[room_id] = commit_seq
            with broker.state_lock:
                payload_members: list[dict[str, Any]] | None = None
                if is_fresh:
                    _refresh_watch_online(members)
                    payload_members = members
                broker.publish_sse(
                    "ack",
                    {
                        "room": room_slug,
                        "conv_id": conv_id,
                        "handle": handle,
                        "last_read_seq": last_read_seq,
                        "acked_seqs": acked_seqs,
                        "members": payload_members,
                    },
                )

    @app.exception_handler(HTTPException)
    async def utf8_http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            media_type="application/json; charset=utf-8",
        )

    @app.exception_handler(RequestValidationError)
    async def safe_validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        encoded = jsonable_encoder(
            exc.errors(),
            custom_encoder={
                bytes: lambda b: b.decode("utf-8", errors="replace"),
                bytearray: lambda b: bytes(b).decode("utf-8", errors="replace"),
                memoryview: lambda b: b.tobytes().decode("utf-8", errors="replace"),
            },
        )
        return JSONResponse(
            status_code=422,
            content={"detail": _sanitize_json_value(encoded)},
            media_type="application/json; charset=utf-8",
        )

    _ROOM_API_RE = re.compile(r"^/api/rooms/([^/]+)(?:/(.*))?$")

    def _is_hook_request(request: Request) -> bool:
        return request.headers.get("x-chatroom-hook") == "1"

    def _should_consume_notice(request: Request) -> bool:
        return (not _is_hook_request(request)) and request.headers.get("x-chatroom-internal") != "1"

    def _attach_agent_notice(
        payload: dict[str, Any],
        conv_id: str | None,
        request: Request,
    ) -> dict[str, Any]:
        request.state.removed_notice_handled = True
        if _is_hook_request(request):
            return payload
        return db.attach_removed_notice(
            payload,
            conv_id,
            consume=_should_consume_notice(request),
        )

    def _raise_if_removed_from_room(
        slug: str,
        conv_id: str | None,
        request: Request,
    ) -> None:
        if _is_hook_request(request):
            return
        notice = db.check_room_slug_removed(
            slug,
            conv_id,
            mark_notified=_should_consume_notice(request),
        )
        if notice:
            request.state.removed_notice_handled = True
            raise HTTPException(status_code=403, detail=notice)

    @app.middleware("http")
    async def host_guard_and_localhost_redirect(request: Request, call_next: Any) -> Any:
        # 1. Prevent DNS rebinding: only accept local Host headers
        raw_host = (request.headers.get("host") or "").strip().lower()
        if raw_host:
            if raw_host.startswith("["):
                hostname = raw_host.split("]", 1)[0] + "]"
            else:
                hostname = raw_host.split(":", 1)[0]
            if hostname not in ALLOWED_HOSTS:
                return JSONResponse(
                    status_code=403,
                    content={"detail": f"Forbidden Host header: {raw_host}"},
                )

        # 2. Safari WebAuthn Touch ID requires http://localhost:<port>, not 127.0.0.1
        if (
            request.method in ("GET", "HEAD")
            and not request.url.path.startswith("/api/")
            and raw_host.startswith("127.0.0.1")
        ):
            port_part = raw_host.split(":", 1)[1] if ":" in raw_host else str(config.DEFAULT_PORT)
            target = f"http://localhost:{port_part}{request.url.path}"
            if request.url.query:
                target += f"?{request.url.query}"
            return RedirectResponse(url=target, status_code=307)

        # 3. Kicked-agent notice enforcement for callers sending X-Chatroom-Conv-Id
        #    (exempt: POST /api/rooms/{slug}/join, admin kick/delete, SSE, raw files, hooks).
        header_conv_id = (request.headers.get("x-chatroom-conv-id") or "").strip()
        path = request.url.path
        room_match = _ROOM_API_RE.match(path)
        room_slug_raw = urllib.parse.unquote(room_match.group(1)) if room_match else None
        room_subpath = (room_match.group(2) or "") if room_match else ""
        is_join_api = bool(room_match and request.method == "POST" and room_subpath == "join")
        is_kick_api = bool(
            room_match
            and (
                (request.method == "POST" and room_subpath == "kick")
                or (request.method == "DELETE" and room_subpath.startswith("members/"))
            )
        )
        notice_eligible = bool(
            header_conv_id
            and path.startswith("/api/")
            and not _is_hook_request(request)
            and not is_join_api
            and not is_kick_api
            and path not in ("/api/events", "/api/files/raw")
        )
        if notice_eligible and room_slug_raw:
            notice = db.check_room_slug_removed(
                room_slug_raw,
                header_conv_id,
                mark_notified=_should_consume_notice(request),
            )
            if notice:
                return JSONResponse(
                    status_code=403,
                    content={"detail": notice},
                    headers={"X-Chatroom-Notice": notice},
                    media_type="application/json; charset=utf-8",
                )

        response = await call_next(request)

        if (
            notice_eligible
            and not getattr(request.state, "removed_notice_handled", False)
            and 200 <= response.status_code < 300
            and response.headers.get("content-type", "").startswith("application/json")
        ):
            removed_rooms, removed_notice = db.consume_agent_removal_notices(
                header_conv_id,
                consume=_should_consume_notice(request),
            )
            if removed_notice:
                body_chunks: list[bytes] = []
                async for chunk in response.body_iterator:
                    body_chunks.append(chunk)
                raw_body = b"".join(body_chunks)
                try:
                    parsed = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    parsed.setdefault("removed_rooms", removed_rooms)
                    parsed.setdefault("removed_notice", removed_notice)
                    resp_headers = {
                        k: v
                        for k, v in response.headers.items()
                        if k.lower() not in ("content-length", "content-type")
                    }
                    resp_headers["X-Chatroom-Notice"] = removed_notice
                    return JSONResponse(
                        status_code=response.status_code,
                        content=parsed,
                        headers=resp_headers,
                        media_type="application/json; charset=utf-8",
                    )
                resp_headers = {
                    k: v
                    for k, v in response.headers.items()
                    if k.lower() != "content-length"
                }
                resp_headers["X-Chatroom-Notice"] = removed_notice
                return Response(
                    content=raw_body,
                    status_code=response.status_code,
                    headers=resp_headers,
                    media_type=response.media_type,
                )
        return response

    # ---- Health & Auth ----

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        with db.db_session() as conn:
            default_room = db.resolve_default_room_slug(conn)
        return {
            "ok": True,
            "default_room": default_room,
            "max_message_chars": config.MAX_MESSAGE_CHARS,
            "soft_zh_chars": config.SOFT_MESSAGE_ZH_CHARS,
            "soft_en_words": config.SOFT_MESSAGE_EN_WORDS,
        }

    @app.get("/api/updates")
    def get_local_updates(limit: int = Query(default=15, ge=1, le=50)) -> dict[str, Any]:
        """Instantaneous local git commit changelog (zero network I/O)."""
        return updates.get_local_updates(limit=limit)

    @app.post("/api/updates/check")
    async def check_remote_updates(limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
        """Non-destructive remote update check (git fetch only; never pulls or modifies files)."""
        return await asyncio.to_thread(updates.check_remote_updates, limit=limit)

    updates_apply_lock = asyncio.Lock()

    @app.post("/api/updates/apply")
    async def apply_remote_updates(req: ApplyUpdatesReq, request: Request) -> dict[str, Any]:
        """Human-verified one-click safe update (Touch ID or password required; clean release branch ff-only)."""
        with db.db_session(write=True) as conn:
            verified_method = auth.verify_human_send_auth(conn, req.auth)
            next_challenge = None
            try:
                next_challenge = auth.create_auth_challenge(
                    conn,
                    origin_header=request.headers.get("origin"),
                    host_header=request.headers.get("host"),
                )
            except HTTPException:
                next_challenge = None

        async with updates_apply_lock:
            result = await asyncio.to_thread(updates.apply_remote_updates)

        result["verified_method"] = verified_method
        result["next_challenge"] = next_challenge
        result["touch_id_available"] = macos.touch_id_available()
        return result

    @app.get("/api/auth/status")
    def auth_status() -> dict[str, Any]:
        with db.db_session() as conn:
            return {
                "password_configured": auth.has_password(conn),
                "credentials": auth.list_credentials(conn),
                "zero_cookie": True,
                "human_handle": config.HUMAN_HANDLE,
                "touch_id_available": macos.touch_id_available(),
            }

    @app.get("/api/auth/biometry")
    def auth_biometry() -> dict[str, Any]:
        return {"touch_id_available": macos.touch_id_available()}

    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return {
            "human_name": config.HUMAN_HANDLE,
            "human_mention_alerts_enabled": config.human_mention_alerts_enabled(),
            "language": config.ui_language(),
        }

    @app.patch("/api/settings")
    def patch_settings(req: UpdateSettingsReq) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if req.human_mention_alerts_enabled is not None:
            updates["human_mention_alerts_enabled"] = bool(req.human_mention_alerts_enabled)
        if req.language is not None:
            lang = req.language.strip().lower()
            if lang not in config.VALID_UI_LANGUAGES:
                raise HTTPException(
                    status_code=400,
                    detail=f"language 必须是 {sorted(config.VALID_UI_LANGUAGES)} 之一",
                )
            updates["language"] = lang
        if updates:
            config.save_settings(updates)
        payload = {
            "human_name": config.HUMAN_HANDLE,
            "human_mention_alerts_enabled": config.human_mention_alerts_enabled(),
            "language": config.ui_language(),
        }
        broker.publish_sse("settings_updated", payload)
        return payload

    @app.post("/api/auth/setup-password")
    def setup_password(req: SetupPasswordReq) -> dict[str, Any]:
        with db.db_session(write=True) as conn:
            auth.set_initial_password(conn, req.password)
        broker.publish_sse("auth_updated", {"password_configured": True})
        return {"ok": True}

    @app.post("/api/auth/change-password")
    def change_password(req: ChangePasswordReq) -> dict[str, Any]:
        with db.db_session(write=True) as conn:
            auth.change_password(conn, req.current_password, req.new_password)
        return {"ok": True}

    @app.post("/api/auth/webauthn/register-options")
    def webauthn_register_options(
        req: WebAuthnRegisterOptionsReq, request: Request
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            return auth.create_registration_options(
                conn,
                password=req.password,
                label=req.label,
                origin_header=request.headers.get("origin"),
                host_header=request.headers.get("host"),
            )

    @app.post("/api/auth/webauthn/register-verify")
    def webauthn_register_verify(req: WebAuthnRegisterVerifyReq) -> dict[str, Any]:
        with db.db_session(write=True) as conn:
            created = auth.verify_and_store_registration(conn, req.challenge_id, req.credential)
        broker.publish_sse("auth_updated", {"passkey_added": created["credential_id"]})
        return {"ok": True, "credential": created}

    @app.delete("/api/auth/webauthn/credentials/{credential_id}")
    def webauthn_delete_credential(credential_id: str, req: WebAuthnDeleteReq) -> dict[str, Any]:
        with db.db_session(write=True) as conn:
            auth.delete_credential(conn, credential_id, req.password)
        broker.publish_sse("auth_updated", {"passkey_removed": credential_id})
        return {"ok": True}

    @app.post("/api/auth/webauthn/challenge")
    def webauthn_challenge(request: Request) -> dict[str, Any]:
        with db.db_session() as conn:
            data = auth.create_auth_challenge(
                conn,
                origin_header=request.headers.get("origin"),
                host_header=request.headers.get("host"),
            )
            return {
                "available": data is not None,
                "challenge": data,
                "touch_id_available": macos.touch_id_available(),
            }

    # ---- Rooms ----

    @app.get("/api/rooms")
    def list_rooms() -> dict[str, Any]:
        alerts_on = config.human_mention_alerts_enabled()
        with db.db_session() as conn:
            rows = conn.execute(
                """
                SELECT r.*,
                       (SELECT COUNT(*) FROM room_members rm WHERE rm.room_id = r.id) AS member_count,
                       (SELECT COALESCE(MAX(seq), 0) FROM messages m WHERE m.room_id = r.id) AS latest_seq,
                       (SELECT COUNT(*) FROM human_alerts ha WHERE ha.room_id = r.id AND ha.dismissed_at IS NULL AND ha.kind = 'mention') AS open_alerts
                FROM rooms r
                WHERE r.archived = 0
                ORDER BY r.id ASC
                """
            ).fetchall()
            out = []
            for r in rows:
                item = dict(r)
                if not alerts_on:
                    item["open_alerts"] = 0
                out.append(item)
            return {"rooms": out}

    @app.post("/api/rooms")
    def create_room(req: CreateRoomReq) -> dict[str, Any]:
        slug = _validate_slug(req.slug)
        title = (req.title or slug).strip()
        desc = (req.description or "").strip()
        max_chars = max(100, min(4000, int(req.board_max_chars)))
        with db.db_session(write=True) as conn:
            existing = db.get_room_by_slug(conn, slug)
            if existing is not None:
                raise HTTPException(status_code=409, detail=f"房间已存在: {existing['slug']}")
            room_dir = config.ensure_room_workspace(slug, title=title, description=desc)
            now = db.utc_now_iso()
            conn.execute(
                """
                INSERT INTO rooms (slug, title, description, collab_dir, board_max_chars, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (slug, title, desc, str(room_dir), max_chars, now),
            )
            created = dict(db.get_room_by_slug(conn, slug))
        broker.publish_sse("room_created", {"room": created})
        return {"room": created}

    @app.patch("/api/rooms/{slug}")
    def rename_room(slug: str, req: RenameRoomReq) -> dict[str, Any]:
        new_slug = _validate_slug(req.new_slug)
        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            old_slug = room_row["slug"]
            room_id = room_row["id"]

            if new_slug.lower() != old_slug.lower():
                dup = conn.execute(
                    "SELECT id FROM rooms WHERE slug = ? COLLATE NOCASE AND id != ?",
                    (new_slug, room_id),
                ).fetchone()
                if dup is not None:
                    raise HTTPException(status_code=409, detail=f"目标房间名已存在: {new_slug}")

            old_dir = Path(room_row["collab_dir"]).resolve()
            new_dir = (config.ROOMS_DIR / new_slug).resolve()
            if old_dir != new_dir or old_dir.name != new_dir.name:
                if old_dir.exists():
                    if old_dir.resolve() == new_dir.resolve():
                        # Case-only rename on case-insensitive APFS
                        tmp_dir = old_dir.with_name(f"._tmp_rename_{secrets.token_hex(4)}")
                        os.rename(old_dir, tmp_dir)
                        os.rename(tmp_dir, new_dir)
                    else:
                        if new_dir.exists():
                            raise HTTPException(
                                status_code=409,
                                detail=f"目标协作目录已存在: {new_dir}",
                            )
                        new_dir.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(old_dir), str(new_dir))
                else:
                    config.ensure_room_workspace(new_slug, title=req.title or new_slug)

                # Rewrite stored file_refs and media_items pointing inside the moved room dir,
                # and backfill any legacy text_body paths under old_dir that older parsers missed.
                old_prefix = str(old_dir) + os.sep
                new_prefix = str(new_dir) + os.sep
                denied_roots = config.sensitive_roots()
                msg_rows = conn.execute(
                    "SELECT id, kind, text_body, file_refs_json, media_items_json FROM messages WHERE room_id = ?",
                    (room_id,),
                ).fetchall()
                for mr in msg_rows:
                    frefs = json.loads(mr["file_refs_json"] or "[]")
                    mitems = json.loads(mr["media_items_json"] or "[]")
                    changed = False
                    seen_fref_paths: set[str] = set()
                    for item in frefs:
                        if not isinstance(item, dict):
                            continue
                        p = str(item.get("path") or "")
                        if p.startswith(old_prefix):
                            p = new_prefix + p[len(old_prefix) :]
                            item["path"] = p
                            changed = True
                        if p:
                            seen_fref_paths.add(p)
                            try:
                                seen_fref_paths.add(str(Path(p).expanduser().resolve()))
                            except Exception:
                                pass
                    if mr["kind"] == "text" and mr["text_body"]:
                        for raw_p in mentions.extract_file_paths(mr["text_body"]):
                            try:
                                raw_resolved = Path(raw_p).expanduser().resolve()
                            except Exception:
                                continue
                            if _is_under(raw_resolved, old_dir) and raw_resolved != old_dir:
                                rel = raw_resolved.relative_to(old_dir)
                            elif (
                                old_dir.name != new_dir.name
                                and _is_under(raw_resolved, new_dir)
                                and raw_resolved != new_dir
                            ):
                                rel = raw_resolved.relative_to(new_dir)
                            else:
                                continue
                            migrated_candidate = new_dir / rel
                            try:
                                migrated_resolved = migrated_candidate.resolve()
                            except Exception:
                                continue
                            if any(
                                migrated_resolved == d or _is_under(migrated_resolved, d)
                                for d in denied_roots
                            ):
                                continue
                            if not _is_under(migrated_resolved, new_dir):
                                continue
                            migrated_str = str(migrated_candidate)
                            resolved_str = str(migrated_resolved)
                            if migrated_str in seen_fref_paths or resolved_str in seen_fref_paths:
                                continue
                            seen_fref_paths.add(migrated_str)
                            seen_fref_paths.add(resolved_str)
                            try:
                                st = os.stat(migrated_str)
                                exists = True
                                is_dir = stat.S_ISDIR(st.st_mode)
                                size = None if is_dir else st.st_size
                            except OSError:
                                exists = False
                                is_dir = False
                                size = None
                            frefs.append(
                                {
                                    "path": migrated_str,
                                    "name": migrated_candidate.name or migrated_str,
                                    "exists": exists,
                                    "is_dir": is_dir,
                                    "size": size,
                                    "ext": migrated_candidate.suffix.lower(),
                                }
                            )
                            changed = True
                    for item in mitems:
                        p = str(item.get("path") or "")
                        if p.startswith(old_prefix):
                            item["path"] = new_prefix + p[len(old_prefix) :]
                            changed = True
                    if changed:
                        conn.execute(
                            "UPDATE messages SET file_refs_json = ?, media_items_json = ? WHERE id = ?",
                            (
                                json.dumps(frefs, ensure_ascii=False),
                                json.dumps(mitems, ensure_ascii=False),
                                mr["id"],
                            ),
                        )

            new_title = req.title.strip() if req.title is not None else new_slug
            new_desc = req.description.strip() if req.description is not None else room_row["description"]
            conn.execute(
                """
                UPDATE rooms
                SET slug = ?, title = ?, description = ?, collab_dir = ?
                WHERE id = ?
                """,
                (new_slug, new_title, new_desc, str(new_dir), room_id),
            )
            updated = dict(conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone())

        broker.publish_sse("room_renamed", {"old_slug": old_slug, "room": updated})
        return {"ok": True, "old_slug": old_slug, "room": updated}

    @app.get("/api/rooms/{slug}")
    def get_room(slug: str) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            room_dict = dict(room_row)
            members = _room_members_payload(conn, room_row["id"])
            board = db.serialize_board(conn, room_row)
        _enrich_members(members)
        _refresh_watch_online(members)
        return {
            "room": room_dict,
            "members": members,
            "board": board,
        }

    @app.get("/api/rooms/{slug}/members")
    def list_room_members(slug: str) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            room_slug = room_row["slug"]
            members = _room_members_payload(conn, room_row["id"])
        _enrich_members(members)
        _refresh_watch_online(members)
        return {
            "room": room_slug,
            "members": members,
        }

    @app.post("/api/rooms/{slug}/join")
    def join_room(slug: str, req: JoinRoomReq, request: Request) -> dict[str, Any]:
        request.state.removed_notice_handled = True
        conv_id = req.conv_id.strip()
        if not conv_id:
            raise HTTPException(status_code=400, detail="conv_id 不能为空")
        handle = _validate_handle(req.handle)
        platform = req.platform.strip().lower()
        if platform == "agy":
            platform = "antigravity"
        if platform not in config.VALID_PLATFORMS:
            raise HTTPException(
                status_code=400,
                detail=f"platform 必须是 {sorted(config.VALID_PLATFORMS)} 之一",
            )
        host_id = (req.host_id or "local").strip() or "local"

        committed_seqs: dict[int, int] = {}
        room_info: dict[str, Any] = {}
        members: list[dict[str, Any]] = []
        with db.db_session(
            write=True,
            on_commit=lambda: _record_room_commits([int(room_info["id"])], committed_seqs),
        ) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            now = db.utc_now_iso()

            existing_agent = conn.execute(
                "SELECT * FROM agents WHERE conv_id = ?",
                (conv_id,),
            ).fetchone()
            if existing_agent is None:
                conn.execute(
                    """
                    INSERT INTO agents
                        (conv_id, platform, platform_session_ref, host_id, default_handle,
                         status, status_updated_at, heartbeat_at, created_at)
                    VALUES (?, ?, ?, ?, ?, 'idle', ?, ?, ?)
                    """,
                    (
                        conv_id,
                        platform,
                        req.platform_session_ref,
                        host_id,
                        handle,
                        now,
                        now,
                        now,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE agents
                    SET platform = ?,
                        platform_session_ref = COALESCE(?, platform_session_ref),
                        host_id = ?,
                        default_handle = ?,
                        heartbeat_at = ?
                    WHERE conv_id = ?
                    """,
                    (platform, req.platform_session_ref, host_id, handle, now, conv_id),
                )

            # Check handle conflict in room with a different conv_id
            conflict = conn.execute(
                """
                SELECT conv_id FROM room_members
                WHERE room_id = ? AND handle = ? COLLATE NOCASE AND conv_id != ?
                """,
                (room_row["id"], handle, conv_id),
            ).fetchone()
            if conflict is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"房间 {room_row['slug']} 中名称 @{handle} 已被会话 {conflict['conv_id']} 占用；"
                        "如因 App 重启导致 ID 变化，请使用 chatroom rebind"
                    ),
                )

            existing_member = conn.execute(
                "SELECT * FROM room_members WHERE room_id = ? AND conv_id = ?",
                (room_row["id"], conv_id),
            ).fetchone()
            if existing_member is None:
                if req.from_start:
                    initial_seq = 0
                else:
                    seq_row = conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) AS m FROM messages WHERE room_id = ?",
                        (room_row["id"],),
                    ).fetchone()
                    initial_seq = int(seq_row["m"])
                initial_include = 1 if (req.include_in_all is None or req.include_in_all) else 0
                conn.execute(
                    """
                    INSERT INTO room_members (room_id, conv_id, handle, last_read_seq, include_in_all, joined_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (room_row["id"], conv_id, handle, initial_seq, initial_include, now),
                )
            else:
                if req.include_in_all is not None:
                    conn.execute(
                        "UPDATE room_members SET handle = ?, include_in_all = ? WHERE room_id = ? AND conv_id = ?",
                        (handle, 1 if req.include_in_all else 0, room_row["id"], conv_id),
                    )
                else:
                    conn.execute(
                        "UPDATE room_members SET handle = ? WHERE room_id = ? AND conv_id = ?",
                        (handle, room_row["id"], conv_id),
                    )

            db.clear_removed_member_notice(conn, room_row["id"], conv_id)
            members = _room_members_payload(conn, room_row["id"])
            room_info = dict(room_row)

        _enrich_members(members)
        _publish_room_members_sse(
            int(room_info["id"]),
            str(room_info["slug"]),
            members,
            committed_seqs[int(room_info["id"])],
        )
        return {
            "ok": True,
            "room": room_info["slug"],
            "collab_dir": room_info["collab_dir"],
            "conv_id": conv_id,
            "handle": handle,
            "platform": platform,
            "host_id": host_id,
        }

    def _remove_room_member(
        slug: str,
        *,
        conv_id: str | None,
        handle: str | None,
        request: Request,
        record_removal_notice: bool = False,
    ) -> dict[str, Any]:
        cid_in = (conv_id or "").strip()
        handle_in = (handle or "").strip().lstrip("@")
        if not cid_in and not handle_in:
            raise HTTPException(status_code=400, detail="请提供要移出的 conv_id 或 handle")

        if not record_removal_notice and cid_in:
            _raise_if_removed_from_room(slug, cid_in, request)

        committed_seqs: dict[int, int] = {}
        room_id = 0
        room_slug = ""
        target_conv_id = ""
        target_handle = ""
        cleared_pending_acks = 0
        cancelled_alarms = 0
        members: list[dict[str, Any]] = []

        with db.db_session(
            write=True,
            on_commit=lambda: _record_room_commits([room_id], committed_seqs),
        ) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            room_id = int(room_row["id"])
            room_slug = str(room_row["slug"])

            if cid_in:
                member_row = conn.execute(
                    "SELECT conv_id, handle FROM room_members WHERE room_id = ? AND conv_id = ?",
                    (room_id, cid_in),
                ).fetchone()
            else:
                member_row = conn.execute(
                    "SELECT conv_id, handle FROM room_members WHERE room_id = ? AND handle = ? COLLATE NOCASE",
                    (room_id, handle_in),
                ).fetchone()
            if member_row is None:
                raise HTTPException(status_code=404, detail="该会话不在此房间中")

            target_conv_id = str(member_row["conv_id"])
            target_handle = str(member_row["handle"])

            conn.execute(
                "DELETE FROM room_members WHERE room_id = ? AND conv_id = ?",
                (room_id, target_conv_id),
            )
            cleared_pending_acks = conn.execute(
                """
                DELETE FROM message_acks
                WHERE room_id = ? AND target_conv_id = ? AND status = 'pending'
                """,
                (room_id, target_conv_id),
            ).rowcount
            cancelled_alarms = conn.execute(
                """
                UPDATE alarms SET state = 'cancelled', next_at = NULL
                WHERE room_id = ? AND target = ? AND state = 'active'
                """,
                (room_id, target_conv_id),
            ).rowcount

            still_pending_elsewhere = conn.execute(
                """
                SELECT 1
                FROM message_acks ma
                JOIN room_members rm ON rm.room_id = ma.room_id AND rm.conv_id = ma.target_conv_id
                JOIN rooms r ON r.id = ma.room_id
                WHERE ma.target_conv_id = ? AND ma.status = 'pending' AND r.archived = 0
                LIMIT 1
                """,
                (target_conv_id,),
            ).fetchone()
            if still_pending_elsewhere is None:
                conn.execute("DELETE FROM codex_wakes WHERE thread_id = ?", (target_conv_id,))

            if record_removal_notice:
                db.record_removed_member_notice(conn, room_id, room_slug, target_conv_id, target_handle)
            else:
                db.clear_removed_member_notice(conn, room_id, target_conv_id)

            members = _room_members_payload(conn, room_id)

        if cancelled_alarms > 0 and hasattr(request.app.state, "alarms"):
            request.app.state.alarms.changed.set()
        if record_removal_notice:
            broker.notify_agent(target_conv_id)
        _enrich_members(members)
        _publish_room_members_sse(room_id, room_slug, members, committed_seqs[room_id])
        resp: dict[str, Any] = {
            "ok": True,
            "room": room_slug,
            "removed": {"conv_id": target_conv_id, "handle": target_handle},
            "cleared_pending_acks": cleared_pending_acks,
            "cancelled_alarms": cancelled_alarms,
            "members": members,
        }
        if not record_removal_notice:
            _attach_agent_notice(resp, target_conv_id, request)
        else:
            request.state.removed_notice_handled = True
        return resp

    @app.post("/api/rooms/{slug}/leave")
    def leave_room(slug: str, req: LeaveRoomReq, request: Request) -> dict[str, Any]:
        return _remove_room_member(
            slug, conv_id=req.conv_id, handle=None, request=request, record_removal_notice=False
        )

    @app.post("/api/rooms/{slug}/kick")
    def kick_room_member(slug: str, req: KickMemberReq, request: Request) -> dict[str, Any]:
        return _remove_room_member(
            slug, conv_id=req.conv_id, handle=req.handle, request=request, record_removal_notice=True
        )

    @app.delete("/api/rooms/{slug}/members/{conv_id}")
    def delete_room_member(slug: str, conv_id: str, request: Request) -> dict[str, Any]:
        return _remove_room_member(
            slug, conv_id=conv_id, handle=None, request=request, record_removal_notice=True
        )

    @app.patch("/api/rooms/{slug}/members/{conv_id}")
    def update_room_member(
        slug: str,
        conv_id: str,
        req: UpdateRoomMemberReq,
    ) -> dict[str, Any]:
        cid = conv_id.strip()
        committed_seqs: dict[int, int] = {}
        room_id = 0
        room_slug = ""
        member_handle = ""
        members: list[dict[str, Any]] = []
        with db.db_session(
            write=True,
            on_commit=lambda: _record_room_commits([room_id], committed_seqs),
        ) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            room_id = int(room_row["id"])
            room_slug = str(room_row["slug"])
            member_row = conn.execute(
                "SELECT handle FROM room_members WHERE room_id = ? AND conv_id = ?",
                (room_id, cid),
            ).fetchone()
            if member_row is None:
                raise HTTPException(status_code=404, detail="该会话不在此房间中")
            member_handle = str(member_row["handle"])
            conn.execute(
                "UPDATE room_members SET include_in_all = ? WHERE room_id = ? AND conv_id = ?",
                (1 if req.include_in_all else 0, room_id, cid),
            )
            members = _room_members_payload(conn, room_id)

        _enrich_members(members)
        _publish_room_members_sse(room_id, room_slug, members, committed_seqs[room_id])
        return {
            "ok": True,
            "room": room_slug,
            "member": {
                "conv_id": cid,
                "handle": member_handle,
                "include_in_all": bool(req.include_in_all),
            },
            "members": members,
        }

    # ---- Agents ----

    @app.get("/api/agents")
    def list_agents() -> dict[str, Any]:
        with db.db_session() as conn:
            rows = conn.execute("SELECT * FROM agents ORDER BY created_at ASC").fetchall()
            agents = []
            for r in rows:
                item = _agent_row_to_dict(r)
                rooms = conn.execute(
                    """
                    SELECT r.slug, rm.handle, rm.last_read_seq
                    FROM room_members rm
                    JOIN rooms r ON r.id = rm.room_id
                    WHERE rm.conv_id = ?
                    ORDER BY r.id ASC
                    """,
                    (r["conv_id"],),
                ).fetchall()
                item["rooms"] = [dict(x) for x in rooms]
                agents.append(item)
        for item in agents:
            _enrich_agent(item)
        _refresh_watch_online(agents)
        return {"agents": agents}

    def _require_local_codex_agent(conv_id: str) -> None:
        with db.db_session() as conn:
            row = conn.execute(
                "SELECT platform, host_id FROM agents WHERE conv_id = ?",
                (conv_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail=f"未注册的 conv_id: {conv_id}")
        if row["platform"] != "codex" or row["host_id"] != "local":
            raise HTTPException(status_code=400, detail="仅支持本机 Codex 会话切换桌面/后台模式")

    @app.post("/api/agents/{conv_id}/codex/mode")
    async def set_agent_codex_mode(
        conv_id: str,
        req: CodexModeReq,
        request: Request,
    ) -> dict[str, Any]:
        cid = conv_id.strip()
        _require_local_codex_agent(cid)
        try:
            ctrl = await request.app.state.codex.set_mode(cid, req.mode)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "ok": True,
            "conv_id": cid,
            "codex_control": ctrl,
            "desktop_url": _codex_desktop_url(cid),
        }

    @app.post("/api/agents/{conv_id}/codex/interrupt")
    async def interrupt_agent_codex_turn(
        conv_id: str,
        req: CodexInterruptReq,
        request: Request,
    ) -> dict[str, Any]:
        cid = conv_id.strip()
        _require_local_codex_agent(cid)
        try:
            res = await request.app.state.codex.interrupt(cid, req.turn_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        ctrl = res.get("control") or request.app.state.codex.get_control(cid)
        out: dict[str, Any] = {
            "ok": bool(res.get("ok")),
            "conv_id": cid,
            "codex_control": ctrl,
            "desktop_url": _codex_desktop_url(cid),
        }
        if res.get("reason"):
            out["reason"] = str(res["reason"])
        return out

    @app.patch("/api/agents/{conv_id}")
    def rename_agent(conv_id: str, req: RenameAgentReq, request: Request) -> dict[str, Any]:
        new_handle = _validate_handle(req.handle)
        if req.room:
            _raise_if_removed_from_room(req.room, conv_id, request)
        committed_seqs: dict[int, int] = {}
        updated_rooms: list[tuple[int, str, list[dict[str, Any]]]] = []
        with db.db_session(
            write=True,
            on_commit=lambda: _record_room_commits(
                [rid for rid, _, _ in updated_rooms], committed_seqs
            ),
        ) as conn:
            agent_row = conn.execute("SELECT * FROM agents WHERE conv_id = ?", (conv_id,)).fetchone()
            if agent_row is None:
                raise HTTPException(status_code=404, detail=f"未注册的 conv_id: {conv_id}")
            if req.room:
                room_row = db.get_room_by_slug(conn, req.room)
                if room_row is None:
                    raise HTTPException(status_code=404, detail=f"房间不存在: {req.room}")
                target_rooms = [room_row]
            else:
                target_rooms = conn.execute(
                    """
                    SELECT r.* FROM rooms r
                    JOIN room_members rm ON rm.room_id = r.id
                    WHERE rm.conv_id = ?
                    """,
                    (conv_id,),
                ).fetchall()
                conn.execute(
                    "UPDATE agents SET default_handle = ? WHERE conv_id = ?",
                    (new_handle, conv_id),
                )

            for r in target_rooms:
                conflict = conn.execute(
                    """
                    SELECT conv_id FROM room_members
                    WHERE room_id = ? AND handle = ? COLLATE NOCASE AND conv_id != ?
                    """,
                    (r["id"], new_handle, conv_id),
                ).fetchone()
                if conflict is not None:
                    raise HTTPException(
                        status_code=409,
                        detail=f"房间 {r['slug']} 中 @{new_handle} 已被占用",
                    )
                conn.execute(
                    "UPDATE room_members SET handle = ? WHERE room_id = ? AND conv_id = ?",
                    (new_handle, r["id"], conv_id),
                )
                updated_rooms.append(
                    (int(r["id"]), str(r["slug"]), _room_members_payload(conn, r["id"]))
                )

        for room_id, room_slug, members in updated_rooms:
            _enrich_members(members)
            _publish_room_members_sse(room_id, room_slug, members, committed_seqs[room_id])
        return _attach_agent_notice({"ok": True, "conv_id": conv_id, "handle": new_handle}, conv_id, request)

    @app.post("/api/agents/rebind")
    def rebind_agent(req: RebindAgentReq, request: Request) -> dict[str, Any]:
        new_id = req.new_conv_id.strip()
        if not new_id:
            raise HTTPException(status_code=400, detail="new_conv_id 不能为空")

        committed_seqs: dict[int, int] = {}
        updated_rooms: list[tuple[int, str, list[dict[str, Any]]]] = []
        with db.db_session(
            write=True,
            on_commit=lambda: _record_room_commits(
                [rid for rid, _, _ in updated_rooms], committed_seqs
            ),
        ) as conn:
            old_id = (req.old_conv_id or "").strip()
            if not old_id:
                if not (req.room and req.handle):
                    raise HTTPException(
                        status_code=400,
                        detail="请提供 old_conv_id，或同时提供 room 与 handle",
                    )
                room_row = db.get_room_by_slug(conn, req.room)
                if room_row is None:
                    raise HTTPException(status_code=404, detail=f"房间不存在: {req.room}")
                m_row = conn.execute(
                    "SELECT conv_id FROM room_members WHERE room_id = ? AND handle = ? COLLATE NOCASE",
                    (room_row["id"], req.handle.strip()),
                ).fetchone()
                if m_row is None:
                    raise HTTPException(
                        status_code=404,
                        detail=f"房间 {room_row['slug']} 中未找到 @{req.handle}",
                    )
                old_id = m_row["conv_id"]

            old_agent = conn.execute("SELECT * FROM agents WHERE conv_id = ?", (old_id,)).fetchone()
            if old_agent is None:
                raise HTTPException(status_code=404, detail=f"未找到旧会话: {old_id}")
            if old_id != new_id:
                dup = conn.execute("SELECT 1 FROM agents WHERE conv_id = ?", (new_id,)).fetchone()
                if dup is not None:
                    raise HTTPException(status_code=409, detail=f"目标 new_conv_id 已存在: {new_id}")
                # Switching to a new conv_id resets old session-scoped context usage and model metadata
                conn.execute("DELETE FROM codex_wakes WHERE thread_id IN (?, ?)", (old_id, new_id))
                conn.execute(
                    """
                    UPDATE agents
                    SET conv_id = ?,
                        codex_mode = 'background',
                        context_used_tokens = NULL,
                        context_limit_tokens = NULL,
                        context_remaining_pct = NULL,
                        context_model = NULL,
                        context_updated_at = NULL
                    WHERE conv_id = ?
                    """,
                    (new_id, old_id),
                )
                conn.execute(
                    "UPDATE messages SET sender_conv_id = ? WHERE sender_conv_id = ?",
                    (new_id, old_id),
                )

            if req.platform_session_ref is not None:
                conn.execute(
                    "UPDATE agents SET platform_session_ref = ? WHERE conv_id = ?",
                    (req.platform_session_ref, new_id),
                )
            if req.host_id is not None:
                conn.execute(
                    "UPDATE agents SET host_id = ? WHERE conv_id = ?",
                    (req.host_id.strip() or "local", new_id),
                )

            room_rows = conn.execute(
                """
                SELECT r.* FROM rooms r
                JOIN room_members rm ON rm.room_id = r.id
                WHERE rm.conv_id = ?
                """,
                (new_id,),
            ).fetchall()
            for r in room_rows:
                updated_rooms.append(
                    (int(r["id"]), str(r["slug"]), _room_members_payload(conn, r["id"]))
                )

        for room_id, room_slug, members in updated_rooms:
            _enrich_members(members)
            _publish_room_members_sse(room_id, room_slug, members, committed_seqs[room_id])
        return _attach_agent_notice({"ok": True, "old_conv_id": old_id, "new_conv_id": new_id}, new_id, request)

    @app.get("/api/quota")
    async def get_quota(refresh: bool = Query(default=False)) -> dict[str, Any]:
        return await asyncio.to_thread(quota.get_quota_snapshot_with_claude, refresh)

    @app.post("/api/quota/claude")
    def report_claude_quota(req: ClaudeQuotaReq) -> dict[str, Any]:
        """Claude Code shows plan limits only inside the session, so the Claude side pushes them here."""
        return quota.store_claude_quota(req.plan, req.source, [b.model_dump() for b in req.buckets])

    @app.get("/api/quota/claude/mod")
    def claude_mod_status() -> dict[str, Any]:
        """Whether the crosstalk-quota mod is installed, which feeds the Claude quota with no model call."""
        if not quota.is_quota_enabled():
            return {
                "plugin": claude_mod.PLUGIN_ID,
                "installed": False,
                "enabled": False,
                "cli": None,
                "error": None,
                "install_command": claude_mod.install_command(),
            }
        return claude_mod.status()

    @app.post("/api/quota/claude/mod/install")
    def claude_mod_install(req: ClaudeModInstallReq) -> dict[str, Any]:
        """Runs `claude plugin install` with fixed arguments. The JSON body keeps a cross-site form out."""
        return claude_mod.install()

    @app.post("/api/agents/{conv_id}/status")
    def update_agent_status(conv_id: str, req: AgentStatusReq, request: Request) -> dict[str, Any]:
        status = req.status.strip().lower()
        if status not in config.VALID_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"status 必须是 {sorted(config.VALID_STATUSES)} 之一",
            )
        if req.context_remaining_pct is not None and not math.isfinite(req.context_remaining_pct):
            raise HTTPException(status_code=400, detail="context_remaining_pct 必须是有限数值")
        now = db.utc_now_iso()
        committed_seqs: dict[int, int] = {}
        updated_rooms: list[tuple[int, str, list[dict[str, Any]]]] = []
        has_usage_update = (
            req.context_used_tokens is not None
            or req.context_limit_tokens is not None
            or req.context_remaining_pct is not None
        )
        has_context_update = req.clear_context or has_usage_update or req.context_model is not None
        with db.db_session(
            write=True,
            on_commit=lambda: _record_room_commits(
                [rid for rid, _, _ in updated_rooms], committed_seqs
            ),
        ) as conn:
            row = conn.execute("SELECT * FROM agents WHERE conv_id = ?", (conv_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"未注册的 conv_id: {conv_id}")

            if has_context_update:
                if req.clear_context:
                    ctx_used = None
                    ctx_limit = None
                    ctx_pct = None
                    ctx_model = None
                    ctx_updated = None
                else:
                    ctx_used = row["context_used_tokens"]
                    ctx_limit = row["context_limit_tokens"]
                    ctx_pct = row["context_remaining_pct"]
                    ctx_model = row["context_model"]
                    ctx_updated = row["context_updated_at"]
                    if req.context_model is not None:
                        ctx_model = req.context_model.strip() or None
                    if req.context_used_tokens is not None or req.context_limit_tokens is not None:
                        if req.context_used_tokens is not None:
                            ctx_used = int(req.context_used_tokens)
                        if req.context_limit_tokens is not None:
                            ctx_limit = int(req.context_limit_tokens)
                        if ctx_used is not None and ctx_limit is not None and ctx_limit > 0:
                            derived_pct = round(
                                max(0.0, min(100.0, ((ctx_limit - ctx_used) / ctx_limit) * 100.0)),
                                1,
                            )
                            if (
                                req.context_remaining_pct is not None
                                and abs(float(req.context_remaining_pct) - derived_pct) > 0.5
                            ):
                                raise HTTPException(
                                    status_code=400,
                                    detail=(
                                        f"context_remaining_pct ({req.context_remaining_pct}%) "
                                        f"与 context_used_tokens/context_limit_tokens 推导值 ({derived_pct}%) 冲突"
                                    ),
                                )
                            ctx_pct = derived_pct
                        else:
                            if req.context_remaining_pct is not None:
                                raise HTTPException(
                                    status_code=400,
                                    detail="同时上报 context_remaining_pct 时需要提供完整的 context_used_tokens 与 context_limit_tokens",
                                )
                            ctx_pct = None
                    elif req.context_remaining_pct is not None:
                        ctx_pct = round(max(0.0, min(100.0, float(req.context_remaining_pct))), 1)
                        ctx_used = None
                        ctx_limit = None
                    if has_usage_update:
                        ctx_updated = now
                conn.execute(
                    """
                    UPDATE agents
                    SET status = ?,
                        status_updated_at = ?,
                        heartbeat_at = CASE WHEN ? THEN ? ELSE heartbeat_at END,
                        host_id = COALESCE(?, host_id),
                        context_used_tokens = ?,
                        context_limit_tokens = ?,
                        context_remaining_pct = ?,
                        context_model = ?,
                        context_updated_at = ?
                    WHERE conv_id = ?
                    """,
                    (
                        status,
                        now,
                        1 if req.heartbeat else 0,
                        now,
                        req.host_id,
                        ctx_used,
                        ctx_limit,
                        ctx_pct,
                        ctx_model,
                        ctx_updated,
                        conv_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE agents
                    SET status = ?,
                        status_updated_at = ?,
                        heartbeat_at = CASE WHEN ? THEN ? ELSE heartbeat_at END,
                        host_id = COALESCE(?, host_id)
                    WHERE conv_id = ?
                    """,
                    (status, now, 1 if req.heartbeat else 0, now, req.host_id, conv_id),
                )

            updated_agent = conn.execute("SELECT * FROM agents WHERE conv_id = ?", (conv_id,)).fetchone()
            agent_dict = _agent_row_to_dict(updated_agent)

            room_rows = conn.execute(
                """
                SELECT r.* FROM rooms r
                JOIN room_members rm ON rm.room_id = r.id
                WHERE rm.conv_id = ?
                """,
                (conv_id,),
            ).fetchall()
            for r in room_rows:
                updated_rooms.append(
                    (int(r["id"]), str(r["slug"]), _room_members_payload(conn, r["id"]))
                )

        # Enrich local Codex session context strictly outside DB_LOCK
        token_usage = _enrich_agent_dict(agent_dict)["token_usage"]
        for room_id, room_slug, members in updated_rooms:
            _enrich_members(members)
            _publish_room_members_sse(room_id, room_slug, members, committed_seqs[room_id])
        if status == "idle":
            broker.notify_agent(conv_id)
        return _attach_agent_notice(
            {
                "ok": True,
                "conv_id": conv_id,
                "status": status,
                "status_updated_at": now,
                "token_usage": token_usage,
            },
            conv_id,
            request,
        )

    @app.get("/api/agents/{conv_id}/unread")
    async def get_agent_unread(
        conv_id: str,
        request: Request,
        room: str | None = None,
        limit: int = Query(default=DEFAULT_UNREAD_LIMIT, ge=0, le=500),
    ) -> dict[str, Any]:
        if room:
            _raise_if_removed_from_room(room, conv_id, request)
        await request.app.state.alarms.before_read(conv_id)
        res = await asyncio.to_thread(read_unread, conv_id, room, limit)
        return _attach_agent_notice(res, conv_id, request)

    def read_unread(conv_id: str, room: str | None, limit: int = DEFAULT_UNREAD_LIMIT) -> dict[str, Any]:
        with db.db_session() as conn:
            agent_row = conn.execute("SELECT * FROM agents WHERE conv_id = ?", (conv_id,)).fetchone()
            if agent_row is None:
                raise HTTPException(status_code=404, detail=f"未注册的 conv_id: {conv_id}")

            if room:
                room_row = db.get_room_by_slug(conn, room)
                if room_row is None:
                    raise HTTPException(status_code=404, detail=f"房间不存在: {room}")
                memberships = conn.execute(
                    """
                    SELECT rm.*, r.slug, r.collab_dir
                    FROM room_members rm
                    JOIN rooms r ON r.id = rm.room_id
                    WHERE rm.conv_id = ? AND rm.room_id = ?
                    """,
                    (conv_id, room_row["id"]),
                ).fetchall()
                if not memberships:
                    raise HTTPException(status_code=404, detail=f"该会话未加入房间 {room_row['slug']}")
            else:
                memberships = conn.execute(
                    """
                    SELECT rm.*, r.slug, r.collab_dir
                    FROM room_members rm
                    JOIN rooms r ON r.id = rm.room_id
                    WHERE rm.conv_id = ? AND r.archived = 0
                    ORDER BY r.id ASC
                    """,
                    (conv_id,),
                ).fetchall()

            room_entries: list[dict[str, Any]] = []
            for m in memberships:
                rid = m["room_id"]
                last_read = int(m["last_read_seq"])
                anchor_row = (
                    conn.execute(
                        "SELECT * FROM messages WHERE room_id = ? AND seq = ?",
                        (rid, last_read),
                    ).fetchone()
                    if last_read > 0
                    else None
                )
                anchor_msg = db.serialize_message(conn, anchor_row) if anchor_row else None

                total_unread = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM messages WHERE room_id = ? AND seq > ?",
                        (rid, last_read),
                    ).fetchone()["c"]
                )
                if limit == 0 or total_unread <= limit:
                    unread_rows = conn.execute(
                        "SELECT * FROM messages WHERE room_id = ? AND seq > ? ORDER BY seq ASC",
                        (rid, last_read),
                    ).fetchall()
                    omitted_count = 0
                    omitted_from_seq: int | None = None
                    omitted_to_seq: int | None = None
                else:
                    unread_rows = conn.execute(
                        """
                        SELECT * FROM (
                            SELECT * FROM messages
                            WHERE room_id = ? AND seq > ?
                            ORDER BY seq DESC
                            LIMIT ?
                        ) sub ORDER BY seq ASC
                        """,
                        (rid, last_read, limit),
                    ).fetchall()
                    first_shown_seq = int(unread_rows[0]["seq"])
                    omitted_bounds = conn.execute(
                        """
                        SELECT COUNT(*) AS c, MIN(seq) AS min_seq, MAX(seq) AS max_seq
                        FROM messages
                        WHERE room_id = ? AND seq > ? AND seq < ?
                        """,
                        (rid, last_read, first_shown_seq),
                    ).fetchone()
                    omitted_count = int(omitted_bounds["c"])
                    omitted_from_seq = (
                        int(omitted_bounds["min_seq"])
                        if omitted_bounds["min_seq"] is not None
                        else None
                    )
                    omitted_to_seq = (
                        int(omitted_bounds["max_seq"])
                        if omitted_bounds["max_seq"] is not None
                        else None
                    )
                unread_msgs = [db.serialize_message(conn, ur) for ur in unread_rows]

                latest_row = conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) AS m FROM messages WHERE room_id = ?",
                    (rid,),
                ).fetchone()
                latest_seq = int(latest_row["m"])

                pending_ack_rows = conn.execute(
                    """
                    SELECT message_seq FROM message_acks
                    WHERE room_id = ? AND target_conv_id = ? AND status = 'pending'
                    ORDER BY message_seq ASC
                    """,
                    (rid, conv_id),
                ).fetchall()
                pending_seqs = [int(x["message_seq"]) for x in pending_ack_rows]
                omitted_pending_seqs = (
                    [
                        s
                        for s in pending_seqs
                        if omitted_from_seq is not None
                        and omitted_to_seq is not None
                        and omitted_from_seq <= s <= omitted_to_seq
                    ]
                    if omitted_count > 0
                    else []
                )

                room_entries.append(
                    {
                        "room": m["slug"],
                        "collab_dir": m["collab_dir"],
                        "handle": m["handle"],
                        "last_read_seq": last_read,
                        "latest_seq": latest_seq,
                        "unread_count": total_unread,
                        "returned_count": len(unread_msgs),
                        "omitted_count": omitted_count,
                        "omitted_from_seq": omitted_from_seq,
                        "omitted_to_seq": omitted_to_seq,
                        "omitted_pending_mention_seqs": omitted_pending_seqs,
                        "truncated": omitted_count > 0,
                        "limit": limit,
                        "anchor_message": anchor_msg,
                        "pending_mention_seqs": pending_seqs,
                        "messages": unread_msgs,
                    }
                )

            agent_dict = _agent_row_to_dict(agent_row)

        _enrich_agent(agent_dict)
        _refresh_watch_online([agent_dict])
        return {
            "conv_id": conv_id,
            "agent": agent_dict,
            "rooms": room_entries,
        }

    # ---- Messages & Ack ----

    @app.get("/api/rooms/{slug}/messages/range")
    def list_messages_range(
        slug: str,
        from_seq: int | None = Query(default=None, ge=1),
        to_seq: int | None = Query(default=None, ge=1),
        from_alias: int | None = Query(default=None, alias="from", ge=1),
        to_alias: int | None = Query(default=None, alias="to", ge=1),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        start = from_seq if from_seq is not None else from_alias
        end = to_seq if to_seq is not None else to_alias
        if start is None and end is None:
            raise HTTPException(
                status_code=400,
                detail="请至少指定 from_seq/from 或 to_seq/to 中的一个范围边界",
            )
        if start is not None and end is not None and start > end:
            raise HTTPException(
                status_code=400,
                detail=f"无效的消息区间: from_seq ({start}) 不能大于 to_seq ({end})",
            )

        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")

            rid = room_row["id"]
            if start is not None and end is not None:
                total_in_range = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM messages WHERE room_id = ? AND seq >= ? AND seq <= ?",
                        (rid, start, end),
                    ).fetchone()["c"]
                )
                rows = conn.execute(
                    "SELECT * FROM messages WHERE room_id = ? AND seq >= ? AND seq <= ? ORDER BY seq ASC LIMIT ?",
                    (rid, start, end, limit),
                ).fetchall()
            elif start is not None:
                total_in_range = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM messages WHERE room_id = ? AND seq >= ?",
                        (rid, start),
                    ).fetchone()["c"]
                )
                rows = conn.execute(
                    "SELECT * FROM messages WHERE room_id = ? AND seq >= ? ORDER BY seq ASC LIMIT ?",
                    (rid, start, limit),
                ).fetchall()
            else:
                assert end is not None
                total_in_range = int(
                    conn.execute(
                        "SELECT COUNT(*) AS c FROM messages WHERE room_id = ? AND seq <= ?",
                        (rid, end),
                    ).fetchone()["c"]
                )
                rows = conn.execute(
                    """
                    SELECT * FROM (
                        SELECT * FROM messages WHERE room_id = ? AND seq <= ? ORDER BY seq DESC LIMIT ?
                    ) sub ORDER BY seq ASC
                    """,
                    (rid, end, limit),
                ).fetchall()

            msgs = []
            for r in rows:
                d = db.serialize_message(conn, r)
                d["room"] = room_row["slug"]
                msgs.append(d)

        returned_count = len(msgs)
        omitted_count = max(0, total_in_range - returned_count)
        truncated = omitted_count > 0
        next_from_seq: int | None = None
        prev_to_seq: int | None = None
        if truncated and msgs:
            if start is not None:
                next_from_seq = int(msgs[-1]["seq"]) + 1
            else:
                prev_to_seq = max(1, int(msgs[0]["seq"]) - 1)

        return {
            "room": room_row["slug"],
            "from_seq": start,
            "to_seq": end,
            "limit": limit,
            "total_in_range": total_in_range,
            "returned_count": returned_count,
            "omitted_count": omitted_count,
            "truncated": truncated,
            "next_from_seq": next_from_seq,
            "prev_to_seq": prev_to_seq,
            "messages": msgs,
        }

    @app.get("/api/rooms/{slug}/messages")
    def list_messages(
        slug: str,
        since: int = Query(default=0, ge=0),
        before: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            if since > 0 and before > 0:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE room_id = ? AND seq > ? AND seq < ? ORDER BY seq ASC LIMIT ?",
                    (room_row["id"], since, before, limit),
                ).fetchall()
            elif since > 0:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE room_id = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
                    (room_row["id"], since, limit),
                ).fetchall()
            elif before > 0:
                rows = conn.execute(
                    """
                    SELECT * FROM (
                        SELECT * FROM messages WHERE room_id = ? AND seq < ? ORDER BY seq DESC LIMIT ?
                    ) sub ORDER BY seq ASC
                    """,
                    (room_row["id"], before, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM (
                        SELECT * FROM messages WHERE room_id = ? ORDER BY seq DESC LIMIT ?
                    ) sub ORDER BY seq ASC
                    """,
                    (room_row["id"], limit),
                ).fetchall()
            msgs = []
            for r in rows:
                d = db.serialize_message(conn, r)
                d["room"] = room_row["slug"]
                msgs.append(d)
            return {"room": room_row["slug"], "messages": msgs}

    @app.get("/api/rooms/{slug}/reports")
    def list_room_reports(
        slug: str,
        only_mentions_human: bool = Query(default=False),
        sender: str | None = Query(default=None),
        include_all_files: bool = Query(default=False),
        include_human: bool = Query(default=False),
        q: str | None = Query(default=None),
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            rows = conn.execute(
                """
                SELECT seq, sender_role, sender_conv_id, sender_handle, text_body,
                       file_refs_json, mentions_json, created_at
                FROM messages
                WHERE room_id = ? AND kind = 'text'
                ORDER BY seq DESC
                """,
                (room_row["id"],),
            ).fetchall()

        rooms_root = config.ROOMS_DIR.resolve()
        this_room_dir = Path(room_row["collab_dir"]).expanduser().resolve()
        denied_roots = config.sensitive_roots()
        sender_filter = sender.strip().lower() if sender and sender.strip() else None
        query_filter = q.strip().lower() if q and q.strip() else None

        norm_cache: dict[str, tuple[str, bool, bool] | None] = {}
        under_rooms_by_norm: dict[str, bool] = {}

        def _resolve_safe(raw_path: str) -> tuple[str, bool, bool] | None:
            if not raw_path:
                return None
            if raw_path in norm_cache:
                return norm_cache[raw_path]
            try:
                resolved = Path(raw_path).expanduser().resolve()
            except Exception:
                norm_cache[raw_path] = None
                return None
            for denied in denied_roots:
                if resolved == denied or _is_under(resolved, denied):
                    norm_cache[raw_path] = None
                    return None
            norm = str(resolved)
            under_rooms = _is_under(resolved, rooms_root)
            under_this_room = _is_under(resolved, this_room_dir) if under_rooms else False
            val = (norm, under_rooms, under_this_room)
            norm_cache[raw_path] = val
            under_rooms_by_norm[norm] = under_rooms
            return val

        all_report_paths: set[str] = set()
        all_senders: set[str] = set()
        recorded_paths: set[str] = set()
        grouped: dict[str, dict[str, Any]] = {}

        # Collect recorded paths across all room messages so servable matches /api/files/raw.
        # Add migrated file_refs_json first (priority + recorded_paths), then backfill any
        # paths from text_body that older parsers missed (e.g. backtick-wrapped or /home/...
        # paths) while deduplicating by normalized path and blocking other rooms' collab_dir
        # paths (such as stale pre-rename slugs).
        parsed_rows: list[tuple[Any, list[str], bool]] = []
        for r in rows:
            raw_refs_json = r["file_refs_json"] or "[]"
            stored_refs = json.loads(raw_refs_json) if raw_refs_json != "[]" else []
            seen_in_msg: set[str] = set()
            msg_paths: list[str] = []

            def _add_path(raw_path: str, is_recorded: bool) -> None:
                res = _resolve_safe(raw_path)
                if res is None:
                    return
                norm, under_rooms, under_this_room = res
                if is_recorded:
                    recorded_paths.add(norm)
                elif under_rooms and not under_this_room:
                    # Retroactive text_body match pointing at a different room (e.g. pre-rename slug)
                    return
                if norm in seen_in_msg:
                    return
                seen_in_msg.add(norm)
                msg_paths.append(norm)

            for fr in stored_refs:
                if isinstance(fr, dict):
                    _add_path(str(fr.get("path") or ""), True)

            if not include_human and r["sender_role"] != "agent":
                continue
            if r["sender_role"] == "agent" and r["sender_conv_id"] is None and r["sender_handle"] == "System":
                continue

            body = r["text_body"] or ""
            if body:
                for raw_p in mentions.extract_file_paths(body):
                    _add_path(raw_p, False)

            if not msg_paths:
                continue
            raw_mentions = r["mentions_json"] or "{}"
            mdata = json.loads(raw_mentions) if raw_mentions != "{}" else {}
            msg_mentions_human = bool(mdata.get("mentions_human"))
            parsed_rows.append((r, msg_paths, msg_mentions_human))

        stat_cache: dict[str, tuple[str, str, bool, bool, int | None, bool]] = {}

        def _inspect_path(norm: str) -> tuple[str, str, bool, bool, int | None, bool]:
            cached = stat_cache.get(norm)
            if cached is not None:
                return cached
            p = Path(norm)
            try:
                st = os.stat(norm)
                exists = True
                is_dir = stat.S_ISDIR(st.st_mode)
                size = None if is_dir else st.st_size
            except OSError:
                exists = False
                is_dir = False
                size = None
            ext = p.suffix.lower()
            servable = exists and not is_dir and (norm in recorded_paths or under_rooms_by_norm.get(norm, False))
            info = (p.name or norm, ext, exists, is_dir, size, servable)
            stat_cache[norm] = info
            return info

        for r, msg_paths, msg_mentions_human in parsed_rows:
            handle = str(r["sender_handle"] or "")
            seq = int(r["seq"])
            created_at = str(r["created_at"] or "")
            conv_id = r["sender_conv_id"]
            excerpt: str | None = None

            msg_matches_filter = True
            if only_mentions_human and not msg_mentions_human:
                msg_matches_filter = False
            if sender_filter and handle.lower() != sender_filter:
                msg_matches_filter = False

            for norm in msg_paths:
                name, ext, exists, is_dir, size, servable = _inspect_path(norm)
                if is_dir:
                    continue
                if not include_all_files and ext not in config.REPORT_EXTS:
                    continue

                all_report_paths.add(norm)
                if handle:
                    all_senders.add(handle)

                if not msg_matches_filter:
                    continue

                entry = grouped.get(norm)
                if entry is None:
                    if excerpt is None:
                        excerpt_raw = " ".join((r["text_body"] or "").split())
                        excerpt = (excerpt_raw[:157] + "…") if len(excerpt_raw) > 160 else excerpt_raw
                    grouped[norm] = {
                        "path": norm,
                        "name": name,
                        "ext": ext,
                        "exists": exists,
                        "size": size,
                        "servable": servable,
                        "previewable": servable and ext in {".md", ".markdown"},
                        "latest_seq": seq,
                        "latest_created_at": created_at,
                        "latest_sender_handle": handle,
                        "latest_sender_conv_id": conv_id,
                        "latest_excerpt": excerpt,
                        "mentions_human": msg_mentions_human,
                        "senders": [handle] if handle else [],
                        "mention_count": 1,
                        "message_seqs": [seq],
                    }
                else:
                    entry["mention_count"] += 1
                    entry["message_seqs"].append(seq)
                    if msg_mentions_human:
                        entry["mentions_human"] = True
                    if handle and handle not in entry["senders"]:
                        entry["senders"].append(handle)

        reports = list(grouped.values())
        if query_filter:
            reports = [
                it
                for it in reports
                if query_filter in it["name"].lower()
                or query_filter in it["path"].lower()
                or query_filter in it["latest_excerpt"].lower()
                or any(query_filter in s.lower() for s in it["senders"])
            ]

        return {
            "room": room_row["slug"],
            "total_count": len(all_report_paths),
            "senders": sorted(all_senders, key=str.lower),
            "reports": reports,
        }

    @app.get("/api/rooms/{slug}/search")
    def search_room_messages(
        slug: str,
        q: str = Query(default=""),
        sender: str | None = Query(default=None),
        limit: int = Query(default=60, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            rows = conn.execute(
                """
                SELECT seq, kind, sender_role, sender_conv_id, sender_handle, text_body,
                       file_refs_json, media_items_json, created_at
                FROM messages
                WHERE room_id = ?
                ORDER BY seq DESC
                """,
                (room_row["id"],),
            ).fetchall()

        raw_query = q.strip()
        seen_terms: set[str] = set()
        terms: list[str] = []
        for tok in raw_query.split():
            low = tok.lower()
            if low and low not in seen_terms:
                seen_terms.add(low)
                terms.append(low)

        sender_filter = sender.strip().lower() if sender and sender.strip() else None
        all_senders: set[str] = set()
        for r in rows:
            h = str(r["sender_handle"] or "").strip()
            if h:
                all_senders.add(h)
        sorted_senders = sorted(all_senders, key=str.lower)

        if not terms and not sender_filter:
            return {
                "room": room_row["slug"],
                "query": raw_query,
                "total_matches": 0,
                "senders": sorted_senders,
                "results": [],
            }

        def _make_excerpt(text: str, match_terms: list[str], max_len: int = 180) -> str:
            cleaned = " ".join(text.split())
            if len(cleaned) <= max_len:
                return cleaned
            low = cleaned.lower()
            hit_pos = -1
            for t in match_terms:
                idx = low.find(t)
                if idx != -1 and (hit_pos == -1 or idx < hit_pos):
                    hit_pos = idx
            if hit_pos == -1:
                return cleaned[: max_len - 1] + "…"
            start = max(0, min(hit_pos - 52, len(cleaned) - max_len))
            end = min(len(cleaned), start + max_len)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(cleaned) else ""
            return f"{prefix}{cleaned[start:end]}{suffix}"

        matched: list[dict[str, Any]] = []
        for r in rows:
            handle = str(r["sender_handle"] or "")
            if sender_filter and handle.lower() != sender_filter:
                continue

            seq = int(r["seq"])
            body = str(r["text_body"] or "")
            file_names: list[str] = []
            raw_refs = r["file_refs_json"] or "[]"
            if raw_refs != "[]":
                for fr in json.loads(raw_refs):
                    if isinstance(fr, dict):
                        name = str(fr.get("name") or "").strip()
                        if not name and fr.get("path"):
                            name = Path(str(fr["path"])).name
                        if name and name not in file_names:
                            file_names.append(name)
            raw_media = r["media_items_json"] or "[]"
            if raw_media != "[]":
                for mi in json.loads(raw_media):
                    if isinstance(mi, dict):
                        fname = str(mi.get("filename") or "").strip()
                        if fname and fname not in file_names:
                            file_names.append(fname)

            if terms:
                haystack = f"{body}\n{handle}\n#{seq}\n{' '.join(file_names)}".lower()
                if not all(t in haystack for t in terms):
                    continue

            display_source = body if body.strip() else ", ".join(file_names)
            matched.append(
                {
                    "seq": seq,
                    "kind": str(r["kind"]),
                    "sender_role": str(r["sender_role"]),
                    "verified_human": r["sender_role"] == "human",
                    "sender_handle": handle,
                    "created_at": str(r["created_at"] or ""),
                    "excerpt": _make_excerpt(display_source, terms),
                    "match_terms": terms,
                    "file_names": file_names,
                }
            )

        page = matched[offset : offset + limit]
        return {
            "room": room_row["slug"],
            "query": raw_query,
            "total_matches": len(matched),
            "senders": sorted_senders,
            "results": page,
        }

    @app.get("/api/rooms/{slug}/calendar")
    def room_activity_calendar(
        slug: str,
        tz_offset_minutes: int = Query(default=0, ge=-840, le=840),
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            rows = conn.execute(
                """
                SELECT seq, created_at
                FROM messages
                WHERE room_id = ?
                ORDER BY seq ASC
                """,
                (room_row["id"],),
            ).fetchall()

        # JS Date.getTimezoneOffset() returns (UTC - local) in minutes, so local = UTC - offset.
        offset_delta = timedelta(minutes=tz_offset_minutes)
        by_day: dict[str, dict[str, Any]] = {}
        for r in rows:
            seq = int(r["seq"])
            raw_ts = str(r["created_at"] or "")
            dt = db.parse_iso(raw_ts)
            if dt is None:
                continue
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            local_day = (dt.astimezone(timezone.utc) - offset_delta).date().isoformat()
            entry = by_day.get(local_day)
            if entry is None:
                by_day[local_day] = {
                    "date": local_day,
                    "count": 1,
                    "first_seq": seq,
                    "last_seq": seq,
                    "first_created_at": raw_ts,
                }
            else:
                entry["count"] += 1
                entry["last_seq"] = seq

        days = [by_day[k] for k in sorted(by_day.keys())]
        return {
            "room": room_row["slug"],
            "tz_offset_minutes": tz_offset_minutes,
            "total_messages": len(rows),
            "first_date": days[0]["date"] if days else None,
            "last_date": days[-1]["date"] if days else None,
            "days": days,
        }

    @app.get("/api/rooms/{slug}/human-messages")
    def list_room_human_message_seqs(slug: str) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            rows = conn.execute(
                """
                SELECT seq
                FROM messages
                WHERE room_id = ? AND sender_role = 'human'
                ORDER BY seq DESC
                """,
                (room_row["id"],),
            ).fetchall()
        return {
            "room": room_row["slug"],
            "seqs": [int(r["seq"]) for r in rows],
        }

    @app.post("/api/rooms/{slug}/messages")
    def agent_send_message(
        slug: str,
        req: AgentSendMessageReq,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> dict[str, Any]:
        conv_id = req.conv_id.strip()
        if not conv_id or conv_id.lower() in config.RESERVED_HANDLES:
            raise HTTPException(status_code=403, detail="Agent 接口严禁使用保留或人类身份")
        _raise_if_removed_from_room(slug, conv_id, request)

        media_items: list[dict[str, Any]] = []
        if req.kind == "media":
            if req.text_body and req.text_body.strip():
                raise HTTPException(status_code=400, detail="媒体消息禁止与文字混排，请拆成两条消息")
            if not req.media_paths:
                raise HTTPException(status_code=400, detail="媒体消息需要至少一个图片或视频路径")
            for raw_p in req.media_paths:
                p = Path(raw_p).expanduser().resolve()
                if not p.exists() or not p.is_file():
                    raise HTTPException(status_code=400, detail=f"媒体文件不存在: {raw_p}")
                mtype = config.classify_media_ext(p.name)
                if mtype is None:
                    raise HTTPException(status_code=400, detail=f"不是支持的图片或视频格式: {p.name}")
                media_items.append(
                    {
                        "media_type": mtype,
                        "path": str(p),
                        "filename": p.name,
                        "size": p.stat().st_size,
                    }
                )
        elif req.kind != "text":
            raise HTTPException(status_code=400, detail="kind 必须为 text 或 media")

        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            member = conn.execute(
                "SELECT * FROM room_members WHERE room_id = ? AND conv_id = ?",
                (room_row["id"], conv_id),
            ).fetchone()
            if member is None:
                raise HTTPException(
                    status_code=403,
                    detail=f"会话 {conv_id} 未加入房间 {room_row['slug']}，请先由 {config.HUMAN_HANDLE} 授权后 join",
                )
            if member["handle"].lower() in config.RESERVED_HANDLES:
                raise HTTPException(status_code=403, detail="禁止使用保留名称发言")

            msg, wake_targets, human_alert = _insert_message_tx(
                conn=conn,
                room_row=room_row,
                kind=req.kind,
                sender_role="agent",
                sender_conv_id=conv_id,
                sender_handle=member["handle"],
                text_body=req.text_body,
                explicit_files=req.file_refs,
                media_items=media_items,
            )

        broker.publish_sse("message", {"room": msg["room"], "message": msg})
        for t in wake_targets:
            broker.notify_agent(t["conv_id"])
        if wake_targets:
            background_tasks.add_task(
                app.state.codex.dispatch, [t["conv_id"] for t in wake_targets]
            )
        if human_alert:
            broker.publish_sse("human_alert", {"alert": human_alert})
            macos.notify_human(
                room=human_alert["room"],
                sender=human_alert["sender_handle"],
                preview=human_alert["preview"],
            )
        return _attach_agent_notice({"message": msg}, conv_id, request)

    @app.post("/api/rooms/{slug}/human-send")
    def human_send_message(
        slug: str,
        req: HumanSendReq,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> dict[str, Any]:
        """
        Human send endpoint:
        - ZERO cookies. Every call verifies Touch ID (single-use WebAuthn challenge) or password.
        - If both media_paths and text_body/file_refs are provided, atomically splits into:
            1) one pure media message
            2) one pure text message
          under the single Touch ID / password verification.
        """
        media_items: list[dict[str, Any]] = []
        for raw_p in req.media_paths:
            p = Path(raw_p).expanduser().resolve()
            if not p.exists() or not p.is_file():
                raise HTTPException(status_code=400, detail=f"媒体文件不存在: {raw_p}")
            mtype = config.classify_media_ext(p.name)
            if mtype is None:
                raise HTTPException(status_code=400, detail=f"不是支持的图片或视频格式: {p.name}")
            media_items.append(
                {
                    "media_type": mtype,
                    "path": str(p),
                    "filename": p.name,
                    "size": p.stat().st_size,
                }
            )

        has_media = len(media_items) > 0
        has_text = bool((req.text_body or "").strip()) or len(req.file_refs) > 0
        if not has_media and not has_text:
            raise HTTPException(status_code=400, detail="发送内容不能为空")

        created_msgs: list[dict[str, Any]] = []
        all_wake_targets: list[dict[str, Any]] = []

        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            verified_method = auth.verify_human_send_auth(conn, req.auth)

            if has_media:
                m_msg, wt, _ = _insert_message_tx(
                    conn=conn,
                    room_row=room_row,
                    kind="media",
                    sender_role="human",
                    sender_conv_id=None,
                    sender_handle=config.HUMAN_HANDLE,
                    media_items=media_items,
                )
                created_msgs.append(m_msg)
                all_wake_targets.extend(wt)

            if has_text:
                t_msg, wt, _ = _insert_message_tx(
                    conn=conn,
                    room_row=room_row,
                    kind="text",
                    sender_role="human",
                    sender_conv_id=None,
                    sender_handle=config.HUMAN_HANDLE,
                    text_body=req.text_body,
                    explicit_files=req.file_refs,
                )
                created_msgs.append(t_msg)
                all_wake_targets.extend(wt)

            # Pre-issue next WebAuthn challenge so Safari always has a fresh one ready!
            next_challenge = None
            try:
                next_challenge = auth.create_auth_challenge(
                    conn,
                    origin_header=request.headers.get("origin"),
                    host_header=request.headers.get("host"),
                )
            except HTTPException:
                next_challenge = None

        for m in created_msgs:
            broker.publish_sse("message", {"room": m["room"], "message": m})
        for t in all_wake_targets:
            broker.notify_agent(t["conv_id"])
        if all_wake_targets:
            background_tasks.add_task(
                app.state.codex.dispatch, [t["conv_id"] for t in all_wake_targets]
            )

        return {
            "ok": True,
            "verified_via": verified_method,
            "messages": created_msgs,
            "next_challenge": next_challenge,
            "touch_id_available": macos.touch_id_available(),
        }

    @app.post("/api/rooms/{slug}/ack")
    def ack_room(
        slug: str,
        req: AckReq,
        request: Request,
        background_tasks: BackgroundTasks,
    ) -> dict[str, Any]:
        conv_id = req.conv_id.strip()
        _raise_if_removed_from_room(slug, conv_id, request)
        now = db.utc_now_iso()
        committed_seqs: dict[int, int] = {}
        room_id = 0
        room_slug = ""
        handle = ""
        new_cursor = 0
        acked_seqs: list[int] = []
        members: list[dict[str, Any]] = []
        with db.db_session(
            write=True,
            on_commit=lambda: _record_room_commits([room_id], committed_seqs),
        ) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            member = conn.execute(
                "SELECT * FROM room_members WHERE room_id = ? AND conv_id = ?",
                (room_row["id"], conv_id),
            ).fetchone()
            if member is None:
                raise HTTPException(status_code=404, detail=f"会话 {conv_id} 不在房间 {room_row['slug']} 中")

            max_row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS m FROM messages WHERE room_id = ?",
                (room_row["id"],),
            ).fetchone()
            max_seq = int(max_row["m"])
            target_seq = max_seq if req.up_to is None else min(max(0, int(req.up_to)), max_seq)
            new_cursor = max(int(member["last_read_seq"]), target_seq)

            conn.execute(
                "UPDATE room_members SET last_read_seq = ? WHERE room_id = ? AND conv_id = ?",
                (new_cursor, room_row["id"], conv_id),
            )
            acked_rows = conn.execute(
                """
                SELECT message_seq FROM message_acks
                WHERE room_id = ? AND target_conv_id = ? AND message_seq <= ? AND status = 'pending'
                """,
                (room_row["id"], conv_id, target_seq),
            ).fetchall()
            acked_seqs = [int(r["message_seq"]) for r in acked_rows]

            conn.execute(
                """
                UPDATE message_acks
                SET status = 'acked', acked_at = ?
                WHERE room_id = ? AND target_conv_id = ? AND message_seq <= ? AND status = 'pending'
                """,
                (now, room_row["id"], conv_id, target_seq),
            )
            members = _room_members_payload(conn, room_row["id"])
            room_id = int(room_row["id"])
            room_slug = str(room_row["slug"])
            handle = str(member["handle"])

        _enrich_members(members)
        _publish_room_ack_sse(
            room_id,
            room_slug,
            conv_id,
            handle,
            new_cursor,
            acked_seqs,
            members,
            committed_seqs[room_id],
        )
        background_tasks.add_task(app.state.codex.dispatch, [conv_id])
        return _attach_agent_notice(
            {
                "ok": True,
                "room": room_slug,
                "conv_id": conv_id,
                "handle": handle,
                "last_read_seq": new_cursor,
                "acked_seqs": acked_seqs,
            },
            conv_id,
            request,
        )

    # ---- Uploads & Local File Actions ----

    @app.post("/api/rooms/{slug}/upload")
    async def upload_file(slug: str, file: UploadFile = File(...)) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            room_dir = Path(room_row["collab_dir"])

        orig_name = Path(file.filename or "upload.bin").name
        safe_name = re.sub(r"[\\/\x00]+", "_", orig_name).strip() or "upload.bin"
        mtype = config.classify_media_ext(safe_name)
        if mtype is None and file.content_type:
            if file.content_type.startswith("image/"):
                mtype = "image"
            elif file.content_type.startswith("video/"):
                mtype = "video"

        subdir = "media" if mtype else "files"
        dest_dir = room_dir / subdir
        dest_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        saved_name = f"{ts}_{secrets.token_hex(2)}_{safe_name}"
        dest_path = dest_dir / saved_name

        content = await file.read()
        dest_path.write_bytes(content)
        resolved = str(dest_path.resolve())
        return {
            "ok": True,
            "path": resolved,
            "name": orig_name,
            "saved_name": saved_name,
            "kind": "media" if mtype else "file",
            "media_type": mtype,
            "size": len(content),
        }

    @app.get("/api/files/raw")
    def open_file_raw(request: Request, path: str = Query(...)) -> Any:
        try:
            p = _validate_servable_file(path)
            if not p.is_file():
                raise HTTPException(status_code=404, detail=f"文件不存在: {path}")
        except HTTPException as exc:
            accept = request.headers.get("accept", "")
            if "text/html" in accept:
                safe_detail = html.escape(str(exc.detail))
                safe_path = html.escape(path)
                page = (
                    "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
                    f"<title>{exc.status_code} 无法打开文件</title>"
                    "<style>body{font-family:-apple-system,BlinkMacSystemFont,sans-serif;max-width:560px;"
                    "margin:64px auto;padding:0 20px;line-height:1.6;color:#111827;}"
                    "code{background:#f1f5f9;padding:2px 6px;border-radius:4px;word-break:break-all;}"
                    ".box{border:1px solid #fecaca;background:#fef2f2;padding:18px 20px;border-radius:12px;}"
                    "h1{margin:0 0 8px;font-size:18px;color:#b91c1c;}</style></head><body>"
                    f"<div class='box'><h1>HTTP {exc.status_code} · 已拦截</h1>"
                    f"<p>{safe_detail}</p>"
                    f"<p>目标路径：<code>{safe_path}</code></p>"
                    "<p style='color:#64748b;font-size:13px;'>这是聊天室的安全保护提示，原文件未被读取、未泄露也未损坏。</p>"
                    "</div></body></html>"
                )
                return HTMLResponse(content=page, status_code=exc.status_code)
            raise
        guessed, _ = mimetypes.guess_type(str(p))
        ext = p.suffix.lower()
        # Ensure Markdown / source / logs render cleanly as UTF-8 text in a new browser tab
        if ext in {
            ".md",
            ".markdown",
            ".txt",
            ".log",
            ".py",
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".json",
            ".yaml",
            ".yml",
            ".toml",
            ".sh",
            ".zsh",
            ".csv",
            ".ini",
            ".cfg",
            ".rs",
            ".go",
            ".c",
            ".cpp",
            ".h",
        }:
            media_type = "text/plain; charset=utf-8"
        else:
            media_type = guessed or "application/octet-stream"
        return FileResponse(
            path=str(p),
            media_type=media_type,
            headers={
                "Content-Disposition": "inline",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/api/files/open-with")
    def file_open_with(req: FileActionReq) -> dict[str, Any]:
        p = _validate_servable_file(req.path)
        macos.open_with_dialog(str(p))
        return {"ok": True, "path": str(p)}

    @app.post("/api/files/reveal")
    def file_reveal(req: FileActionReq) -> dict[str, Any]:
        p = _validate_servable_file(req.path)
        macos.reveal_in_finder(str(p))
        return {"ok": True, "path": str(p)}

    # ---- Pinned Board ----

    @app.get("/api/rooms/{slug}/board")
    def get_board(slug: str) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            return db.serialize_board(conn, room_row)

    @app.put("/api/rooms/{slug}/board/{key}")
    def put_board_item(slug: str, key: str, req: BoardSetReq, request: Request) -> dict[str, Any]:
        caller_conv_id = (req.conv_id or request.headers.get("x-chatroom-conv-id") or "").strip() or None
        if caller_conv_id:
            _raise_if_removed_from_room(slug, caller_conv_id, request)
        clean_key = key.strip()
        if not BOARD_KEY_RE.match(clean_key):
            raise HTTPException(status_code=400, detail="board key 仅支持字母/数字/._-，长度 1-48")
        label = req.label.strip()
        value = req.value.strip()
        if not label or not value:
            raise HTTPException(status_code=400, detail="label 与 value 均不能为空")

        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")

            other_rows = conn.execute(
                "SELECT label, value FROM board_items WHERE room_id = ? AND key != ?",
                (room_row["id"], clean_key),
            ).fetchall()
            other_chars = sum(len(r["label"]) + len(r["value"]) for r in other_rows)
            new_total = other_chars + len(label) + len(value)
            max_chars = int(room_row["board_max_chars"])
            if new_total > max_chars:
                raise HTTPException(
                    status_code=400,
                    detail=f"状态栏总字数 {new_total} 超出上限 {max_chars}（当前其他条目已占 {other_chars}）",
                )

            updated_by_val = req.updated_by.strip() or config.HUMAN_HANDLE
            if req.conv_id:
                m_row = conn.execute(
                    "SELECT handle FROM room_members WHERE room_id = ? AND conv_id = ?",
                    (room_row["id"], req.conv_id.strip()),
                ).fetchone()
                if m_row is not None:
                    updated_by_val = f"@{m_row['handle']}"

            conn.execute(
                """
                INSERT INTO board_items (room_id, key, label, value, icon, sort_order, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(room_id, key) DO UPDATE SET
                    label = excluded.label,
                    value = excluded.value,
                    icon = excluded.icon,
                    sort_order = excluded.sort_order,
                    updated_by = excluded.updated_by,
                    updated_at = excluded.updated_at
                """,
                (
                    room_row["id"],
                    clean_key,
                    label,
                    value,
                    req.icon.strip() if req.icon else None,
                    int(req.sort_order),
                    updated_by_val,
                    db.utc_now_iso(),
                ),
            )
            board = db.serialize_board(conn, room_row)

        broker.publish_sse("board_updated", {"room": board["room"], "board": board})
        if caller_conv_id:
            return _attach_agent_notice(board, caller_conv_id, request)
        return board

    @app.delete("/api/rooms/{slug}/board/{key}")
    def delete_board_item(slug: str, key: str, request: Request) -> dict[str, Any]:
        caller_conv_id = (request.headers.get("x-chatroom-conv-id") or "").strip() or None
        if caller_conv_id:
            _raise_if_removed_from_room(slug, caller_conv_id, request)
        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            conn.execute(
                "DELETE FROM board_items WHERE room_id = ? AND key = ?",
                (room_row["id"], key.strip()),
            )
            board = db.serialize_board(conn, room_row)
        broker.publish_sse("board_updated", {"room": board["room"], "board": board})
        if caller_conv_id:
            return _attach_agent_notice(board, caller_conv_id, request)
        return board

    # ---- Human Alerts (@human & Pinned Messages) ----

    def _build_pin_preview(msg_row: Any) -> str:
        body = (msg_row["text_body"] or "").replace("\n", " ").strip()
        if body:
            return body[:200]
        media_items = json.loads(msg_row["media_items_json"] or "[]")
        if media_items:
            names = [str(m.get("filename") or "media") for m in media_items if isinstance(m, dict)]
            if names:
                return f"[MEDIA] {', '.join(names)}"[:200]
        file_refs = json.loads(msg_row["file_refs_json"] or "[]")
        if file_refs:
            names = [str(f.get("name") or f.get("path") or "file") for f in file_refs if isinstance(f, dict)]
            if names:
                return f"[FILE] {', '.join(names)}"[:200]
        return f"#{msg_row['seq']}"

    @app.get("/api/alerts")
    def list_alerts() -> dict[str, Any]:
        mentions_on = config.human_mention_alerts_enabled()
        with db.db_session() as conn:
            if mentions_on:
                rows = conn.execute(
                    """
                    SELECT ha.id, ha.room_id, r.slug AS room, ha.message_seq,
                           ha.sender_handle, ha.preview, ha.kind, ha.created_at, ha.dismissed_at
                    FROM human_alerts ha
                    JOIN rooms r ON r.id = ha.room_id
                    WHERE ha.dismissed_at IS NULL AND r.archived = 0
                    ORDER BY ha.id DESC
                    """
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT ha.id, ha.room_id, r.slug AS room, ha.message_seq,
                           ha.sender_handle, ha.preview, ha.kind, ha.created_at, ha.dismissed_at
                    FROM human_alerts ha
                    JOIN rooms r ON r.id = ha.room_id
                    WHERE ha.dismissed_at IS NULL AND ha.kind = 'pin' AND r.archived = 0
                    ORDER BY ha.id DESC
                    """
                ).fetchall()
            return {"alerts": [dict(r) for r in rows]}

    @app.post("/api/rooms/{slug}/messages/{seq}/pin")
    def pin_message(slug: str, seq: int) -> dict[str, Any]:
        now = db.utc_now_iso()
        already_pinned = False
        alert: dict[str, Any] = {}
        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            msg_row = conn.execute(
                "SELECT * FROM messages WHERE room_id = ? AND seq = ?",
                (room_row["id"], seq),
            ).fetchone()
            if msg_row is None:
                raise HTTPException(status_code=404, detail=f"消息不存在: #{seq}")
            existing = conn.execute(
                """
                SELECT ha.id, ha.room_id, r.slug AS room, ha.message_seq,
                       ha.sender_handle, ha.preview, ha.kind, ha.created_at, ha.dismissed_at
                FROM human_alerts ha
                JOIN rooms r ON r.id = ha.room_id
                WHERE ha.room_id = ? AND ha.message_seq = ? AND ha.kind = 'pin' AND ha.dismissed_at IS NULL
                ORDER BY ha.id DESC
                LIMIT 1
                """,
                (room_row["id"], seq),
            ).fetchone()
            if existing is not None:
                already_pinned = True
                alert = dict(existing)
            else:
                preview = _build_pin_preview(msg_row)
                cur = conn.execute(
                    """
                    INSERT INTO human_alerts (room_id, message_seq, sender_handle, preview, kind, created_at, dismissed_at)
                    VALUES (?, ?, ?, ?, 'pin', ?, NULL)
                    """,
                    (room_row["id"], seq, msg_row["sender_handle"], preview, now),
                )
                alert = {
                    "id": cur.lastrowid,
                    "room_id": room_row["id"],
                    "room": room_row["slug"],
                    "message_seq": seq,
                    "sender_handle": msg_row["sender_handle"],
                    "preview": preview,
                    "kind": "pin",
                    "created_at": now,
                    "dismissed_at": None,
                }
        if not already_pinned:
            broker.publish_sse("human_alert", {"alert": alert})
        return {"ok": True, "already_pinned": already_pinned, "alert": alert}

    @app.delete("/api/rooms/{slug}/messages/{seq}/pin")
    def unpin_message(slug: str, seq: int) -> dict[str, Any]:
        now = db.utc_now_iso()
        unpinned_ids: list[int] = []
        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            rows = conn.execute(
                """
                SELECT id FROM human_alerts
                WHERE room_id = ? AND message_seq = ? AND kind = 'pin' AND dismissed_at IS NULL
                """,
                (room_row["id"], seq),
            ).fetchall()
            unpinned_ids = [int(r["id"]) for r in rows]
            if unpinned_ids:
                conn.execute(
                    """
                    UPDATE human_alerts SET dismissed_at = ?
                    WHERE room_id = ? AND message_seq = ? AND kind = 'pin' AND dismissed_at IS NULL
                    """,
                    (now, room_row["id"], seq),
                )
        for aid in unpinned_ids:
            broker.publish_sse("alert_dismissed", {"id": aid})
        return {"ok": True, "unpinned_ids": unpinned_ids}

    @app.post("/api/alerts/dismiss-all")
    def dismiss_all_alerts() -> dict[str, Any]:
        now = db.utc_now_iso()
        with db.db_session(write=True) as conn:
            cur = conn.execute(
                "UPDATE human_alerts SET dismissed_at = ? WHERE dismissed_at IS NULL AND kind = 'mention'",
                (now,),
            )
        broker.publish_sse("alerts_cleared", {"cleared": cur.rowcount})
        return {"ok": True, "cleared": cur.rowcount}

    @app.post("/api/alerts/{alert_id}/dismiss")
    def dismiss_alert(alert_id: int) -> dict[str, Any]:
        now = db.utc_now_iso()
        with db.db_session(write=True) as conn:
            conn.execute(
                "UPDATE human_alerts SET dismissed_at = ? WHERE id = ?",
                (now, alert_id),
            )
        broker.publish_sse("alert_dismissed", {"id": alert_id})
        return {"ok": True, "id": alert_id}

    # ---- Wake API ----

    @app.get("/api/wake/agent/{conv_id}/pending")
    def wake_agent_pending(
        conv_id: str,
        request: Request,
        cooldown: int = Query(default=config.DEFAULT_COOLDOWN_SECONDS, ge=0),
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            res = _query_agent_pending(conn, conv_id, cooldown_seconds=cooldown)
        return _attach_agent_notice(res, conv_id, request)

    @app.get("/api/wake/agent/{conv_id}/wait")
    async def wake_agent_wait(
        conv_id: str,
        request: Request,
        timeout: int = Query(default=0, ge=0),
        cooldown: int = Query(default=config.DEFAULT_COOLDOWN_SECONDS, ge=0),
        only_idle: bool = Query(default=True),
    ) -> dict[str, Any]:
        """
        Long-poll wait for a single agent across all rooms (Antigravity Reactive Wakeup).
        Marks the agent's wake channel online while connected.
        """
        request.state.removed_notice_handled = True
        ev = broker.register_agent_waiter(conv_id)
        deadline = (asyncio.get_running_loop().time() + timeout) if timeout > 0 else None
        try:
            while True:
                if broker.shutting_down or await request.is_disconnected():
                    return {"woken": False, "disconnected": True, "items": []}
                ev.clear()
                with db.db_session() as conn:
                    res = _query_agent_pending(conn, conv_id, cooldown_seconds=cooldown)
                removed_rooms, removed_notice = db.consume_agent_removal_notices(
                    conv_id,
                    consume=True,
                    include_notified_if_no_rooms=True,
                )
                if res.get("registered"):
                    agent = res["agent"]
                    ready = (not only_idle) or (agent["status"] != "busy")
                    if ready:
                        request.app.state.alarms.collect(conv_id, ev, res)
                    if removed_notice:
                        return {
                            "woken": True,
                            "removed": True,
                            "removed_rooms": removed_rooms,
                            "removed_notice": removed_notice,
                            **res,
                        }
                    if ready and res["items"]:
                        return {"woken": True, **res}
                elif removed_notice:
                    return {
                        "woken": True,
                        "removed": True,
                        "removed_rooms": removed_rooms,
                        "removed_notice": removed_notice,
                        **res,
                    }
                wait_slice = 25.0
                if deadline is not None:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        return {"woken": False, "timed_out": True, "items": []}
                    wait_slice = min(wait_slice, remaining)

                try:
                    await asyncio.wait_for(ev.wait(), timeout=wait_slice)
                except asyncio.TimeoutError:
                    continue
        finally:
            broker.unregister_agent_waiter(conv_id, ev)

    @app.post("/api/wake/delivered")
    def mark_delivered(req: MarkDeliveredReq, request: Request) -> dict[str, Any]:
        cid = req.conv_id.strip()
        _raise_if_removed_from_room(req.room, cid, request)
        now = db.utc_now_iso()
        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, req.room)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {req.room}")
            cur = conn.execute(
                """
                UPDATE message_acks
                SET delivered_at = ?
                WHERE room_id = ? AND target_conv_id = ? AND message_seq <= ? AND status = 'pending'
                """,
                (now, room_row["id"], cid, int(req.up_to)),
            )
        return _attach_agent_notice(
            {"ok": True, "updated": cur.rowcount, "delivered_at": now},
            cid,
            request,
        )

    # ---- SSE Stream ----

    @app.get("/api/events")
    async def sse_events(request: Request) -> StreamingResponse:
        q = broker.subscribe_sse()

        async def event_gen() -> AsyncIterator[str]:
            try:
                yield "event: connected\ndata: {}\n\n"
                while not broker.shutting_down:
                    if await request.is_disconnected():
                        break
                    try:
                        chunk = await asyncio.wait_for(q.get(), timeout=20.0)
                        if chunk is None:
                            break
                        yield chunk
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                broker.unsubscribe_sse(q)

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ---- Static Web UI ----

    if config.WEB_DIST_DIR.exists():
        assets_dir = config.WEB_DIST_DIR / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        def serve_spa(full_path: str) -> Any:
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            candidate = (config.WEB_DIST_DIR / full_path).resolve()
            if (
                full_path
                and candidate.exists()
                and candidate.is_file()
                and str(candidate).startswith(str(config.WEB_DIST_DIR.resolve()))
            ):
                return FileResponse(str(candidate))
            index_file = config.WEB_DIST_DIR / "index.html"
            if index_file.exists():
                return FileResponse(str(index_file))
            return HTMLResponse("<h1>Agent Chatroom UI not built yet.</h1>", status_code=503)
    else:

        @app.get("/")
        def root_placeholder() -> HTMLResponse:
            return HTMLResponse(
                "<h1>Agent Chatroom Backend Running</h1><p>Build web/dist to serve the UI.</p>"
            )

    return app


app = create_app()
