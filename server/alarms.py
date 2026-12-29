"""Durable alarms for the single-process chatroom. Never replay a missed wake."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from . import codex_queue, config, db
from .events import broker

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/rooms/{slug}/alarms")
JITTER = 2.0  # scheduling tolerance, not a retry interval
CONTROL = "ChatroomCtrl"
TAIPEI = ZoneInfo("Asia/Taipei")
NAME_PATTERN = r"^[a-zA-Z0-9_.:-]+$"


class AlarmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    conv_id: str = Field(min_length=1)
    target: str | None = None
    message: str = Field(default="", max_length=500)
    after: int | None = Field(default=None, gt=0)
    at: str | None = None
    every: int | None = Field(default=None, gt=0)
    count: int | None = Field(default=None, gt=0, le=2**63-1)
    name: str | None = Field(default=None, max_length=100, pattern=NAME_PATTERN)
    timeout: int | None = Field(default=None, gt=0)


class Signal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(max_length=100, pattern=NAME_PATTERN)
    event_id: str | None = Field(default=None, min_length=1, max_length=200)


def schedule(req: AlarmRequest, now: float) -> float | None:
    if sum(x is not None for x in (req.after, req.at, req.every, req.name)) != 1:
        raise HTTPException(422, "请指定且只指定一个 after / at / every / name")
    if req.count and not req.every or req.timeout and not req.name:
        raise HTTPException(422, "count 仅用于周期，timeout 仅用于命名触发")
    try:
        if req.at is not None:
            local = datetime.fromtimestamp(now, TAIPEI)
            if "T" not in req.at and ":" in req.at and " " not in req.at:
                when = datetime.strptime(req.at, "%H:%M").time()
                dt = datetime.combine(local.date(), when, TAIPEI)
                if dt <= local:
                    dt += timedelta(days=1)
            else:
                dt = datetime.fromisoformat(req.at)
                if not dt.tzinfo:
                    dt = dt.replace(tzinfo=TAIPEI)
            if dt.timestamp() <= now:
                raise ValueError
            return dt.timestamp()
        seconds = req.after or req.every or req.timeout
        if seconds:
            return (datetime.fromtimestamp(now, timezone.utc) + timedelta(seconds=seconds)).timestamp()
    except (OverflowError, ValueError, OSError):
        raise HTTPException(422, "请输入有效的未来日期时间或 HH:MM（Asia/Taipei）") from None
    return None


def room(conn, slug: str, cid: str | None = None):
    r = db.get_room_by_slug(conn, slug)
    if r is None or r["archived"]:
        raise HTTPException(404, "房间不存在或已归档")
    if cid is not None and not conn.execute(
        "SELECT 1 FROM room_members WHERE room_id=? AND conv_id=?", (r["id"], cid)
    ).fetchone():
        raise HTTPException(403, "请先入房")
    return r


def describe(conn, aid: int):
    row = conn.execute("""
        SELECT a.id, r.slug AS room, owner.handle AS creator, target.handle AS target,
               a.message, a.name, a.next_at, a.period, a.remaining, a.state,
               f.state AS last_result, f.reason, f.due_at AS last_due
        FROM alarms a JOIN rooms r ON r.id=a.room_id
        LEFT JOIN room_members owner ON owner.room_id=a.room_id AND owner.conv_id=a.creator
        LEFT JOIN room_members target ON target.room_id=a.room_id AND target.conv_id=a.target
        LEFT JOIN alarm_runs f ON f.id=(SELECT MAX(id) FROM alarm_runs WHERE alarm_id=a.id)
        WHERE a.id=?""", (aid,)).fetchone()
    data = dict(row)
    for key in ("next_at", "last_due"):
        if data[key] is not None:
            data[key] = datetime.fromtimestamp(data[key], TAIPEI).isoformat(timespec="seconds")
    return data


def _ensure_member_or_removed(slug: str, cid: str | None, *, mark_notified: bool = True) -> None:
    if cid is None:
        return
    notice = db.check_room_slug_removed(slug, cid, mark_notified=mark_notified)
    if notice:
        raise HTTPException(403, notice)


def _attach_alarm_notice(result: dict, conv_id: str | None, request: Request) -> dict:
    request.state.removed_notice_handled = True
    if request.headers.get("x-chatroom-hook") == "1":
        return result
    consume = request.headers.get("x-chatroom-internal") != "1"
    return db.attach_removed_notice(result, conv_id, consume=consume)


@router.post("")
async def create_alarm(slug: str, req: AlarmRequest, request: Request):
    _ensure_member_or_removed(slug, req.conv_id, mark_notified=request.headers.get("x-chatroom-hook") != "1")
    with db.db_session(write=True) as conn:
        rid = room(conn, slug, req.conv_id)["id"]
        member = conn.execute(
            "SELECT conv_id FROM room_members WHERE room_id=? AND handle=? COLLATE NOCASE",
            (rid, req.target.lstrip("@")),
        ).fetchone() if req.target else None
        if req.target and not member:
            raise HTTPException(404, "目标不在这个房间")
        target = member[0] if member else req.conv_id
        due = schedule(req, time.time())
        aid = conn.execute("""
            INSERT INTO alarms(room_id,creator,target,message,name,next_at,period,remaining)
            VALUES(?,?,?,?,?,?,?,?)""",
            (rid, req.conv_id, target, req.message, req.name, due, req.every,
             req.count if req.every else 1),
        ).lastrowid
        result = describe(conn, aid)
    request.app.state.alarms.changed.set()
    return _attach_alarm_notice(result, req.conv_id, request)


@router.get("")
def list_alarms(slug: str, conv_id: str, request: Request, history: bool = False):
    _ensure_member_or_removed(slug, conv_id, mark_notified=request.headers.get("x-chatroom-hook") != "1")
    with db.db_session() as conn:
        rid = room(conn, slug, conv_id)["id"]
        ids = conn.execute("""
            SELECT id FROM alarms WHERE room_id=? AND (creator=? OR target=?)
            AND (? OR state='active') ORDER BY id DESC""", (rid, conv_id, conv_id, history))
        result = {"alarms": [describe(conn, row[0]) for row in ids]}
    return _attach_alarm_notice(result, conv_id, request)


@router.delete("/{aid}")
async def cancel_alarm(slug: str, aid: int, conv_id: str, request: Request):
    _ensure_member_or_removed(slug, conv_id, mark_notified=request.headers.get("x-chatroom-hook") != "1")
    with db.db_session(write=True) as conn:
        rid = room(conn, slug, conv_id)["id"]
        if not conn.execute("""
            UPDATE alarms SET state='cancelled', next_at=NULL
            WHERE room_id=? AND id=? AND state='active' AND (creator=? OR target=?)""",
            (rid, aid, conv_id, conv_id),
        ).rowcount:
            raise HTTPException(404, "找不到该会话可取消的活动闹钟")
        result = describe(conn, aid)
    request.app.state.alarms.changed.set()
    return _attach_alarm_notice(result, conv_id, request)


def reserve(conn, alarm, due: float, steps: int = 1):
    remaining = alarm["remaining"]
    if remaining is not None:
        remaining = max(0, remaining - steps)
    repeat = bool(alarm["period"] and remaining != 0)
    conn.execute("UPDATE alarms SET remaining=?, next_at=?, state=? WHERE id=?", (
        remaining, due + steps * alarm["period"] if repeat else None,
        "active" if repeat else "done", alarm["id"],
    ))
    return conn.execute(
        "INSERT INTO alarm_runs(alarm_id,due_at) VALUES(?,?)", (alarm["id"], due)
    ).lastrowid


@router.post("/trigger")
async def trigger(slug: str, signal: Signal, request: Request):
    service = request.app.state.alarms
    with db.db_session(write=True) as conn:
        rid = room(conn, slug)["id"]
        now = time.time()
        if signal.event_id and not conn.execute(
            "INSERT OR IGNORE INTO alarm_signals VALUES(?,?,?)",
            (rid, signal.name, signal.event_id),
        ).rowcount:
            return {"matched": [], "duplicate": True}
        jobs = conn.execute("""
            SELECT * FROM alarms WHERE room_id=? AND name=? AND state='active'
            AND (next_at IS NULL OR next_at>?) ORDER BY id""", (rid, signal.name, now)).fetchall()
        runs = [reserve(conn, job, now) for job in jobs]
    for run in runs:
        service.launch(run)
    service.changed.set()
    return {"matched": [job["id"] for job in jobs], "duplicate": False}


def control_room(conn):
    row = db.get_room_by_slug(conn, CONTROL)
    if not row:
        path = config.ensure_room_workspace(CONTROL)
        conn.execute("INSERT INTO rooms(slug,title,collab_dir,created_at) VALUES(?,?,?,?)",
                     (CONTROL, CONTROL, str(path), db.utc_now_iso()))
        row = db.get_room_by_slug(conn, CONTROL)
    return row


def context(conn, run_id: int):
    return conn.execute("""
        SELECT f.alarm_id, f.due_at, a.name, a.message, a.target, a.room_id,
               r.slug, r.archived, t.handle, owner.handle AS creator, u.platform, u.host_id
        FROM alarm_runs f JOIN alarms a ON f.alarm_id=a.id JOIN rooms r ON a.room_id=r.id
        JOIN agents u ON u.conv_id=a.target
        LEFT JOIN room_members t ON t.room_id=a.room_id AND t.conv_id=a.target
        LEFT JOIN room_members owner ON owner.room_id=a.room_id AND owner.conv_id=a.creator
        WHERE f.id=? AND f.state='sending'""", (run_id,)).fetchone()


def finish(run_id: int, reason: str | None = None):
    """Write exactly one notice, with an explicit recipient, never parsing the note."""
    with db.db_session(write=True) as conn:
        row = context(conn, run_id)
        if not row:
            return None
        if not row["handle"] or not row["creator"] or row["archived"]:
            reason = reason or "房间或成员已不可用"
        rid, slug = row["room_id"], row["slug"]
        label = f"闹钟 #{row['alarm_id']}"
        if row["name"]:
            label += f" · {row['name']}"
        if reason:
            dest = control_room(conn)
            rid, slug = dest["id"], dest["slug"]
            due = datetime.fromtimestamp(row["due_at"], TAIPEI).strftime("%m-%d %H:%M:%S")
            who = row["handle"] or row["target"][:12]
            text = f"⏰ {label} 未送达 · {row['slug']} / {who} · {due} 台北时间 · {reason}。本次不补发。"
            targets = []
        else:
            text = f"⏰ {label} · {row['creator']} → {row['handle']}：{row['message'] or '请查看聊天室未读。'}"
            targets = [{"conv_id": row["target"], "handle": row["handle"]}]
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM messages WHERE room_id=?", (rid,)).fetchone()[0]
        now = db.utc_now_iso()
        mentions = {"targets": targets, "resolved": [t["handle"] for t in targets],
                    "raw": [], "is_all": False, "mentions_human": False, "alarm_id": row["alarm_id"]}
        conn.execute("""
            INSERT INTO messages(room_id,seq,kind,sender_role,sender_handle,text_body,mentions_json,created_at)
            VALUES (?,?,'text','agent','System',?,?,?)""", (rid, seq, text, json.dumps(mentions), now))
        if targets:
            # Already handed off. Keep normal unread/ack semantics, but never enqueue a second wake.
            conn.execute("""INSERT INTO message_acks
                (room_id,message_seq,target_conv_id,target_handle,delivered_at) VALUES(?,?,?,?,?)""",
                (rid, seq, row["target"], row["handle"], now))
        conn.execute("UPDATE alarm_runs SET state=?, reason=? WHERE id=?",
                     ("missed" if reason else "sent", reason, run_id))
        message = db.serialize_message(conn, conn.execute(
            "SELECT * FROM messages WHERE room_id=? AND seq=?", (rid, seq)).fetchone())
        message["room"] = slug
    broker.publish_sse("message", {"room": slug, "message": message})
    return message if targets else None


class Scheduler:
    def __init__(self):
        self.changed = asyncio.Event()
        self.tasks: set[asyncio.Task] = set()
        self.offers: dict[int, tuple[frozenset[asyncio.Event], float, asyncio.Future]] = {}
        self.queuing: dict[str, set[asyncio.Task]] = {}
        self.stopped = False

    def launch(self, run_id: int):
        task = asyncio.create_task(self.deliver(run_id))
        self.tasks.add(task)
        self.tasks = {t for t in self.tasks if not t.done()}

    async def deliver(self, run_id: int):
        try:
            with db.db_session() as conn:
                row = context(conn, run_id)
            if not row:
                return
            cid = row["target"]
            deadline = row["due_at"] + JITTER
            if not row["handle"] or not row["creator"] or row["archived"]:
                reason = "成员已离房或房间已归档"
            elif time.time() > deadline:
                reason = "已错过调度时间"
            elif row["platform"] == "codex" and row["host_id"] == "local":
                # The native turn can start before the subprocess returns. Unread waits
                # for this handoff only, so a failed dispatch leaves no stale inbox item.
                def queue_now():
                    return time.time() <= deadline and codex_queue.queue_alarm(cid)

                active = self.queuing.setdefault(cid, set())
                task = asyncio.current_task()
                active.add(task)
                try:
                    ok = await asyncio.to_thread(queue_now)
                    finish(run_id, None if ok else "Codex 未能入队")
                finally:
                    active.discard(task)
                    if not active:
                        self.queuing.pop(cid)
                return
            elif row["platform"] in ("claude", "antigravity") and broker.is_agent_watch_online(cid):
                future = asyncio.get_running_loop().create_future()
                self.offers[run_id] = (broker.current_agent_waiters(cid), deadline, future)
                try:
                    broker.notify_agent(cid)
                    await asyncio.wait_for(future, max(0, deadline - time.time()))
                    return
                except asyncio.TimeoutError:
                    reason = "在线连接未及时领取"
                finally:
                    self.offers.pop(run_id, None)
            else:
                reason = "当前没有可用的唤醒通道"
            finish(run_id, reason)
        except Exception:
            log.exception("Alarm dispatch failed: %s", run_id)
            finish(run_id, "投递异常")

    def collect(self, cid: str, waiter: asyncio.Event, result: dict):
        """Only an actual ready /wait response may claim an alarm, not a pending probe."""
        for run_id, (waiters, deadline, future) in list(self.offers.items()):
            if waiter not in waiters or future.done() or time.time() > deadline:
                continue
            message = finish(run_id)
            future.set_result(None)
            if message:
                seq = message["seq"]
                item = next((i for i in result["items"] if i["room"] == message["room"]), None)
                if item is None:
                    with db.db_session() as conn:
                        member = conn.execute("""
                            SELECT rm.handle,rm.last_read_seq,r.collab_dir FROM room_members rm
                            JOIN rooms r ON r.id=rm.room_id WHERE rm.conv_id=? AND rm.room_id=?""",
                            (cid, message["room_id"])).fetchone()
                    item = {**result["agent"], **dict(member), "room": message["room"],
                            "trigger_seqs": [], "triggers": []}
                    result["items"].append(item)
                item["trigger_seqs"].append(seq)
                item["latest_seq"] = item["latest_trigger_seq"] = seq
                item["unread_count"] = seq - item["last_read_seq"]
                item["triggers"].append({"seq": seq, "sender_handle": "System", "sender_role": "agent",
                                         "preview": message["text_body"][:160], "created_at": message["created_at"]})

    async def before_read(self, conv_id: str):
        active = tuple(self.queuing.get(conv_id, ()))
        if active:
            await asyncio.wait(active)

    def tick(self, now: float, startup: bool = False):
        missed = []
        launches = []
        with db.db_session(write=True) as conn:
            if startup:
                missed.extend((r[0], "上次服务在投递期间退出，结果未知") for r in
                              conn.execute("SELECT id FROM alarm_runs WHERE state='sending'"))
            jobs = conn.execute("""
                SELECT * FROM alarms WHERE state='active' AND next_at<=? ORDER BY next_at""",
                (now,)).fetchall()
            for job in jobs:
                due = job["next_at"]
                period = job["period"]
                steps = 1 + math.floor((now - due) / period) if period else 1
                if job["remaining"] is not None:
                    steps = min(steps, job["remaining"])
                if startup or now - due > JITTER or steps > 1 or job["name"]:
                    reason = "命名触发超时" if job["name"] else f"错过 {steps} 次计划时刻"
                    missed.append((reserve(conn, job, due, steps), reason))
                else:
                    launches.append(reserve(conn, job, due))
            next_at = conn.execute("SELECT MIN(next_at) FROM alarms WHERE state='active'").fetchone()[0]
        for run_id, reason in missed:
            finish(run_id, reason)
        for run_id in launches:
            self.launch(run_id)
        return next_at

    async def run(self):
        boot = True
        while not self.stopped:
            self.changed.clear()
            try:
                due = self.tick(time.time(), startup=boot)
                boot = False
                # A monotonic event-loop timer may pause during laptop sleep.
                delay = None if due is None else min(30, max(0, due - time.time()))
            except sqlite3.Error:
                log.exception("Alarm scheduler DB error")
                delay = 5
            try:
                await asyncio.wait_for(self.changed.wait(), delay)
            except asyncio.TimeoutError:
                pass

    async def close(self):
        self.stopped = True
        self.changed.set()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
