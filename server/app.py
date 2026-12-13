from __future__ import annotations

import asyncio
import html
import json
import mimetypes
import os
import re
import secrets
import shutil
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, config, db, macos, mentions
from .events import broker

ROOM_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
HANDLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
BOARD_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$")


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


def _agent_row_to_dict(row: Any) -> dict[str, Any]:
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
        "created_at": row["created_at"],
    }


def _room_members_payload(conn: Any, room_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT rm.handle, rm.last_read_seq, rm.joined_at,
               a.conv_id, a.platform, a.platform_session_ref, a.host_id,
               a.default_handle, a.status, a.status_updated_at, a.heartbeat_at, a.created_at
        FROM room_members rm
        JOIN agents a ON a.conv_id = rm.conv_id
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
        item["joined_at"] = r["joined_at"]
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
        members = _room_members_payload(conn, room_id)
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
        agent_row = conn.execute(
            "SELECT platform FROM agents WHERE conv_id = ?",
            (target["conv_id"],),
        ).fetchone()
        wake_targets.append(
            {
                "conv_id": target["conv_id"],
                "handle": target["handle"],
                "platform": agent_row["platform"] if agent_row else "other",
            }
        )

    human_alert: dict[str, Any] | None = None
    if parsed_mentions.get("mentions_human"):
        preview = (body or "").replace("\n", " ").strip()[:200]
        cur = conn.execute(
            """
            INSERT INTO human_alerts (room_id, message_seq, sender_handle, preview, created_at, dismissed_at)
            VALUES (?, ?, ?, ?, ?, NULL)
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


def _query_platform_pending(
    conn: Any,
    platform: str,
    only_idle: bool = False,
    cooldown_seconds: int = config.DEFAULT_COOLDOWN_SECONDS,
) -> list[dict[str, Any]]:
    """
    Query ALL sessions on `platform` that have pending unacked mentions across ALL rooms.
    By default (`only_idle=False`), returns BOTH idle and non-idle sessions so external
    watchers (like Codex) can inspect native state directly and never get stuck on stale `busy`.
    """
    agent_rows = conn.execute(
        "SELECT conv_id, status, status_updated_at FROM agents WHERE platform = ? ORDER BY conv_id",
        (platform,),
    ).fetchall()

    results: list[dict[str, Any]] = []
    for a in agent_rows:
        if only_idle and a["status"] != "idle":
            continue
        res = _query_agent_pending(conn, a["conv_id"], cooldown_seconds=cooldown_seconds)
        results.extend(res["items"])
    return results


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


class LeaveRoomReq(BaseModel):
    conv_id: str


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


# ---- FastAPI App ----


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    broker.reset_shutdown()
    db.init_db()
    try:
        yield
    finally:
        broker.begin_shutdown()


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

    @app.exception_handler(HTTPException)
    async def utf8_http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            media_type="application/json; charset=utf-8",
        )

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
        return await call_next(request)

    # ---- Health & Auth ----

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "default_room": config.DEFAULT_ROOM_SLUG,
            "max_message_chars": config.MAX_MESSAGE_CHARS,
            "soft_zh_chars": config.SOFT_MESSAGE_ZH_CHARS,
            "soft_en_words": config.SOFT_MESSAGE_EN_WORDS,
        }

    @app.get("/api/auth/status")
    def auth_status() -> dict[str, Any]:
        with db.db_session() as conn:
            return {
                "password_configured": auth.has_password(conn),
                "credentials": auth.list_credentials(conn),
                "zero_cookie": True,
                "human_handle": config.HUMAN_HANDLE,
            }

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
            return {"available": data is not None, "challenge": data}

    # ---- Rooms ----

    @app.get("/api/rooms")
    def list_rooms() -> dict[str, Any]:
        with db.db_session() as conn:
            rows = conn.execute(
                """
                SELECT r.*,
                       (SELECT COUNT(*) FROM room_members rm WHERE rm.room_id = r.id) AS member_count,
                       (SELECT COALESCE(MAX(seq), 0) FROM messages m WHERE m.room_id = r.id) AS latest_seq,
                       (SELECT COUNT(*) FROM human_alerts ha WHERE ha.room_id = r.id AND ha.dismissed_at IS NULL) AS open_alerts
                FROM rooms r
                WHERE r.archived = 0
                ORDER BY r.id ASC
                """
            ).fetchall()
            return {"rooms": [dict(r) for r in rows]}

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

                # Rewrite stored file_refs and media_items pointing inside the moved room dir
                old_prefix = str(old_dir) + os.sep
                new_prefix = str(new_dir) + os.sep
                msg_rows = conn.execute(
                    "SELECT id, file_refs_json, media_items_json FROM messages WHERE room_id = ?",
                    (room_id,),
                ).fetchall()
                for mr in msg_rows:
                    frefs = json.loads(mr["file_refs_json"] or "[]")
                    mitems = json.loads(mr["media_items_json"] or "[]")
                    changed = False
                    for item in frefs:
                        p = str(item.get("path") or "")
                        if p.startswith(old_prefix):
                            item["path"] = new_prefix + p[len(old_prefix) :]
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
            return {
                "room": dict(room_row),
                "members": _room_members_payload(conn, room_row["id"]),
                "board": db.serialize_board(conn, room_row),
                "watchers": {
                    p: broker.get_watcher_status(p) for p in ("antigravity", "claude", "codex")
                },
            }

    @app.get("/api/rooms/{slug}/members")
    def list_room_members(slug: str) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            return {
                "room": room_row["slug"],
                "members": _room_members_payload(conn, room_row["id"]),
            }

    @app.post("/api/rooms/{slug}/join")
    def join_room(slug: str, req: JoinRoomReq) -> dict[str, Any]:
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

        with db.db_session(write=True) as conn:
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
                conn.execute(
                    """
                    INSERT INTO room_members (room_id, conv_id, handle, last_read_seq, joined_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (room_row["id"], conv_id, handle, initial_seq, now),
                )
            else:
                conn.execute(
                    "UPDATE room_members SET handle = ? WHERE room_id = ? AND conv_id = ?",
                    (handle, room_row["id"], conv_id),
                )

            members = _room_members_payload(conn, room_row["id"])
            room_info = dict(room_row)

        broker.publish_sse("members_updated", {"room": room_info["slug"], "members": members})
        return {
            "ok": True,
            "room": room_info["slug"],
            "collab_dir": room_info["collab_dir"],
            "conv_id": conv_id,
            "handle": handle,
            "platform": platform,
            "host_id": host_id,
        }

    @app.post("/api/rooms/{slug}/leave")
    def leave_room(slug: str, req: LeaveRoomReq) -> dict[str, Any]:
        with db.db_session(write=True) as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            cur = conn.execute(
                "DELETE FROM room_members WHERE room_id = ? AND conv_id = ?",
                (room_row["id"], req.conv_id.strip()),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="该会话不在此房间中")
            members = _room_members_payload(conn, room_row["id"])
            room_slug = room_row["slug"]
        broker.publish_sse("members_updated", {"room": room_slug, "members": members})
        return {"ok": True, "room": room_slug}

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
            return {"agents": agents}

    @app.patch("/api/agents/{conv_id}")
    def rename_agent(conv_id: str, req: RenameAgentReq) -> dict[str, Any]:
        new_handle = _validate_handle(req.handle)
        updated_rooms: list[tuple[str, list[dict[str, Any]]]] = []
        with db.db_session(write=True) as conn:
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
                updated_rooms.append((r["slug"], _room_members_payload(conn, r["id"])))

        for room_slug, members in updated_rooms:
            broker.publish_sse("members_updated", {"room": room_slug, "members": members})
        return {"ok": True, "conv_id": conv_id, "handle": new_handle}

    @app.post("/api/agents/rebind")
    def rebind_agent(req: RebindAgentReq) -> dict[str, Any]:
        new_id = req.new_conv_id.strip()
        if not new_id:
            raise HTTPException(status_code=400, detail="new_conv_id 不能为空")

        updated_rooms: list[tuple[str, list[dict[str, Any]]]] = []
        with db.db_session(write=True) as conn:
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
                conn.execute(
                    "UPDATE agents SET conv_id = ? WHERE conv_id = ?",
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
                updated_rooms.append((r["slug"], _room_members_payload(conn, r["id"])))

        for room_slug, members in updated_rooms:
            broker.publish_sse("members_updated", {"room": room_slug, "members": members})
        return {"ok": True, "old_conv_id": old_id, "new_conv_id": new_id}

    @app.post("/api/agents/{conv_id}/status")
    def update_agent_status(conv_id: str, req: AgentStatusReq) -> dict[str, Any]:
        status = req.status.strip().lower()
        if status not in config.VALID_STATUSES:
            raise HTTPException(
                status_code=400,
                detail=f"status 必须是 {sorted(config.VALID_STATUSES)} 之一",
            )
        now = db.utc_now_iso()
        updated_rooms: list[tuple[str, list[dict[str, Any]]]] = []
        platform: str | None = None
        with db.db_session(write=True) as conn:
            row = conn.execute("SELECT * FROM agents WHERE conv_id = ?", (conv_id,)).fetchone()
            if row is None:
                raise HTTPException(status_code=404, detail=f"未注册的 conv_id: {conv_id}")
            platform = row["platform"]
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
            room_rows = conn.execute(
                """
                SELECT r.* FROM rooms r
                JOIN room_members rm ON rm.room_id = r.id
                WHERE rm.conv_id = ?
                """,
                (conv_id,),
            ).fetchall()
            for r in room_rows:
                updated_rooms.append((r["slug"], _room_members_payload(conn, r["id"])))

        for room_slug, members in updated_rooms:
            broker.publish_sse("members_updated", {"room": room_slug, "members": members})
        if status == "idle":
            broker.notify_agent(conv_id, platform)
        return {"ok": True, "conv_id": conv_id, "status": status, "status_updated_at": now}

    @app.get("/api/agents/{conv_id}/unread")
    def get_agent_unread(conv_id: str, room: str | None = None) -> dict[str, Any]:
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

                unread_rows = conn.execute(
                    "SELECT * FROM messages WHERE room_id = ? AND seq > ? ORDER BY seq ASC",
                    (rid, last_read),
                ).fetchall()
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

                room_entries.append(
                    {
                        "room": m["slug"],
                        "collab_dir": m["collab_dir"],
                        "handle": m["handle"],
                        "last_read_seq": last_read,
                        "latest_seq": latest_seq,
                        "unread_count": len(unread_msgs),
                        "anchor_message": anchor_msg,
                        "pending_mention_seqs": pending_seqs,
                        "messages": unread_msgs,
                    }
                )

            return {
                "conv_id": conv_id,
                "agent": _agent_row_to_dict(agent_row),
                "rooms": room_entries,
            }

    # ---- Messages & Ack ----

    @app.get("/api/rooms/{slug}/messages")
    def list_messages(
        slug: str,
        since: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            room_row = db.get_room_by_slug(conn, slug)
            if room_row is None:
                raise HTTPException(status_code=404, detail=f"房间不存在: {slug}")
            if since > 0:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE room_id = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
                    (room_row["id"], since, limit),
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

    @app.post("/api/rooms/{slug}/messages")
    def agent_send_message(slug: str, req: AgentSendMessageReq) -> dict[str, Any]:
        conv_id = req.conv_id.strip()
        if not conv_id or conv_id.lower() in config.RESERVED_HANDLES:
            raise HTTPException(status_code=403, detail="Agent 接口严禁使用保留或人类身份")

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
                    detail=f"会话 {conv_id} 未加入房间 {room_row['slug']}，请先由 Human 授权后 join",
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
            broker.notify_agent(t["conv_id"], t["platform"])
        if human_alert:
            broker.publish_sse("human_alert", {"alert": human_alert})
            macos.notify_human(
                room=human_alert["room"],
                sender=human_alert["sender_handle"],
                preview=human_alert["preview"],
            )
        return {"message": msg}

    @app.post("/api/rooms/{slug}/human-send")
    def human_send_message(slug: str, req: HumanSendReq, request: Request) -> dict[str, Any]:
        """
        Human human send endpoint:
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
            broker.notify_agent(t["conv_id"], t["platform"])

        return {
            "ok": True,
            "verified_via": verified_method,
            "messages": created_msgs,
            "next_challenge": next_challenge,
        }

    @app.post("/api/rooms/{slug}/ack")
    def ack_room(slug: str, req: AckReq) -> dict[str, Any]:
        conv_id = req.conv_id.strip()
        now = db.utc_now_iso()
        with db.db_session(write=True) as conn:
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
            room_slug = room_row["slug"]
            handle = member["handle"]

        broker.publish_sse(
            "ack",
            {
                "room": room_slug,
                "conv_id": conv_id,
                "handle": handle,
                "last_read_seq": new_cursor,
                "acked_seqs": acked_seqs,
                "members": members,
            },
        )
        return {
            "ok": True,
            "room": room_slug,
            "conv_id": conv_id,
            "handle": handle,
            "last_read_seq": new_cursor,
            "acked_seqs": acked_seqs,
        }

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
    def put_board_item(slug: str, key: str, req: BoardSetReq) -> dict[str, Any]:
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
        return board

    @app.delete("/api/rooms/{slug}/board/{key}")
    def delete_board_item(slug: str, key: str) -> dict[str, Any]:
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
        return board

    # ---- Human Alerts (@Human) ----

    @app.get("/api/alerts")
    def list_alerts() -> dict[str, Any]:
        with db.db_session() as conn:
            rows = conn.execute(
                """
                SELECT ha.id, ha.room_id, r.slug AS room, ha.message_seq,
                       ha.sender_handle, ha.preview, ha.created_at, ha.dismissed_at
                FROM human_alerts ha
                JOIN rooms r ON r.id = ha.room_id
                WHERE ha.dismissed_at IS NULL
                ORDER BY ha.id DESC
                """
            ).fetchall()
            return {"alerts": [dict(r) for r in rows]}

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

    # ---- Wake & Watcher API ----

    @app.get("/api/wake/agent/{conv_id}/pending")
    def wake_agent_pending(
        conv_id: str,
        cooldown: int = Query(default=config.DEFAULT_COOLDOWN_SECONDS, ge=0),
    ) -> dict[str, Any]:
        with db.db_session() as conn:
            return _query_agent_pending(conn, conv_id, cooldown_seconds=cooldown)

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
        ev = broker.register_agent_waiter(conv_id)
        deadline = (asyncio.get_running_loop().time() + timeout) if timeout > 0 else None
        try:
            while True:
                if broker.shutting_down:
                    return {"woken": False, "disconnected": True, "items": []}
                ev.clear()
                with db.db_session() as conn:
                    res = _query_agent_pending(conn, conv_id, cooldown_seconds=cooldown)
                if res.get("registered"):
                    agent = res["agent"]
                    ready = (not only_idle) or (agent["status"] != "busy")
                    if ready and res["items"]:
                        return {"woken": True, **res}
                if broker.shutting_down or await request.is_disconnected():
                    return {"woken": False, "disconnected": True, "items": []}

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

    @app.get("/api/wake/platform/{platform}/pending")
    def wake_platform_pending(
        platform: str,
        only_idle: bool = Query(default=False),
        cooldown: int = Query(default=config.DEFAULT_COOLDOWN_SECONDS, ge=0),
    ) -> dict[str, Any]:
        p = platform.strip().lower()
        if p == "agy":
            p = "antigravity"
        with db.db_session() as conn:
            items = _query_platform_pending(
                conn, p, only_idle=only_idle, cooldown_seconds=cooldown
            )
        return {
            "platform": p,
            "only_idle": only_idle,
            "cooldown": cooldown,
            "items": items,
            "watcher": broker.get_watcher_status(p),
        }

    @app.get("/api/wake/platform/{platform}/wait")
    async def wake_platform_wait(
        platform: str,
        request: Request,
        only_idle: bool = Query(default=False),
        timeout: int = Query(default=0, ge=0),
        cooldown: int = Query(default=config.DEFAULT_COOLDOWN_SECONDS, ge=0),
    ) -> dict[str, Any]:
        p = platform.strip().lower()
        if p == "agy":
            p = "antigravity"
        ev = broker.register_platform_waiter(p)
        deadline = (asyncio.get_running_loop().time() + timeout) if timeout > 0 else None
        try:
            while True:
                if broker.shutting_down:
                    return {"woken": False, "disconnected": True, "platform": p, "items": []}
                ev.clear()
                broker.record_watcher_heartbeat(p)
                with db.db_session() as conn:
                    items = _query_platform_pending(
                        conn, p, only_idle=only_idle, cooldown_seconds=cooldown
                    )
                if items:
                    return {
                        "woken": True,
                        "platform": p,
                        "only_idle": only_idle,
                        "items": items,
                    }
                if broker.shutting_down or await request.is_disconnected():
                    return {"woken": False, "disconnected": True, "platform": p, "items": []}

                wait_slice = 25.0
                if deadline is not None:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        return {"woken": False, "timed_out": True, "platform": p, "items": []}
                    wait_slice = min(wait_slice, remaining)
                try:
                    await asyncio.wait_for(ev.wait(), timeout=wait_slice)
                except asyncio.TimeoutError:
                    continue
        finally:
            broker.unregister_platform_waiter(p, ev)

    @app.post("/api/wake/delivered")
    def mark_delivered(req: MarkDeliveredReq) -> dict[str, Any]:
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
                (now, room_row["id"], req.conv_id.strip(), int(req.up_to)),
            )
        return {"ok": True, "updated": cur.rowcount, "delivered_at": now}

    @app.post("/api/wake/platform/{platform}/heartbeat")
    def watcher_heartbeat(platform: str) -> dict[str, Any]:
        p = platform.strip().lower()
        if p == "agy":
            p = "antigravity"
        ts = broker.record_watcher_heartbeat(p)
        return {"ok": True, "platform": p, "timestamp": ts}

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
