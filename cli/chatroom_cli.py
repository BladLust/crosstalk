#!/usr/bin/env python3
from __future__ import annotations

import argparse
import getpass
import http.client
import ipaddress
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 42917
MAX_CONTEXT_TOKENS = (1 << 63) - 1


def _bounded_non_negative_int(value: str) -> int:
    try:
        v = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"必须为整数: {value}") from exc
    if v < 0 or v > MAX_CONTEXT_TOKENS:
        raise argparse.ArgumentTypeError(f"整数超出有效范围 [0, {MAX_CONTEXT_TOKENS}]: {value}")
    return v


def _bounded_positive_int(value: str) -> int:
    try:
        v = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"必须为正整数: {value}") from exc
    if v <= 0 or v > MAX_CONTEXT_TOKENS:
        raise argparse.ArgumentTypeError(f"正整数超出有效范围 [1, {MAX_CONTEXT_TOKENS}]: {value}")
    return v


def _finite_pct(value: str) -> float:
    try:
        v = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"必须为数值: {value}") from exc
    if not math.isfinite(v) or v < 0.0 or v > 100.0:
        raise argparse.ArgumentTypeError(f"百分比必须为 [0, 100] 内的有限数值: {value}")
    return v


def get_base_url(override: str | None = None) -> str:
    if override:
        return override.rstrip("/")
    env_url = os.environ.get("CHATROOM_URL")
    if env_url:
        return env_url.rstrip("/")
    port = os.environ.get("CHATROOM_PORT", str(DEFAULT_PORT))
    return f"http://{DEFAULT_HOST}:{port}"


def _is_loopback_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _LoopbackBypassProxyHandler(urllib.request.ProxyHandler):
    def proxy_open(self, req: urllib.request.Request, proxy: str, type: str):
        if _is_loopback_host(urllib.parse.urlparse(req.full_url).hostname):
            return None
        return super().proxy_open(req, proxy, type)


def _urlopen(req: urllib.request.Request, timeout: float | None = None):
    opener = urllib.request.build_opener(_LoopbackBypassProxyHandler())
    return opener.open(req, timeout=timeout)


def api_request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    base_url: str | None = None,
    timeout: float | None = 15.0,
    *,
    conv_id: str | None = None,
    include_conv_header: bool = True,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    url = get_base_url(base_url) + path
    data = None
    headers = {"Accept": "application/json"}
    if include_conv_header:
        cid_hdr = (conv_id or os.environ.get("CHATROOM_ID") or "").strip()
        if cid_hdr:
            headers["X-Chatroom-Conv-Id"] = cid_hdr
    if extra_headers:
        headers.update(extra_headers)
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            if isinstance(parsed, dict) and not parsed.get("removed_notice"):
                hdr_notice = resp.headers.get("X-Chatroom-Notice")
                if hdr_notice:
                    parsed["removed_notice"] = hdr_notice
            return parsed
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw).get("detail", raw)
        except Exception:
            detail = raw
        print(f"Error ({e.code}): {detail}", file=sys.stderr)
        sys.exit(1)
    except (TimeoutError, OSError) as e:
        if isinstance(e, urllib.error.URLError):
            reason = e.reason
            print(
                f"Error: 无法连接 chatroom 服务 ({get_base_url(base_url)}): {reason}\n"
                "请确认已运行 `chatroom serve`。",
                file=sys.stderr,
            )
            sys.exit(2)
        if isinstance(e, TimeoutError):
            print(
                f"Error: 请求 chatroom 服务超时 ({get_base_url(base_url)}{path}, timeout={timeout}s)",
                file=sys.stderr,
            )
            sys.exit(2)
        raise


def _print_removed_notice(data: dict[str, Any]) -> None:
    notice = data.get("removed_notice")
    if notice:
        print(f"Notice: {notice}")


def resolve_conv_id(explicit: str | None) -> str:
    cid = (explicit or os.environ.get("CHATROOM_ID") or "").strip()
    if not cid:
        print("Error: 请传入 --id <conv-id> 或设置环境变量 CHATROOM_ID", file=sys.stderr)
        sys.exit(1)
    return cid


def resolve_room(explicit_room: str | None, conv_id: str, base_url: str | None) -> str:
    if explicit_room:
        return explicit_room.strip()
    data = api_request(
        "GET",
        f"/api/agents/{urllib.parse.quote(conv_id, safe='')}/unread",
        base_url=base_url,
        conv_id=conv_id,
        extra_headers={"X-Chatroom-Internal": "1"},
    )
    rooms = data.get("rooms", [])
    if len(rooms) == 1:
        return rooms[0]["room"]
    if len(rooms) == 0:
        if data.get("removed_notice"):
            print(f"Error: {data['removed_notice']}", file=sys.stderr)
        else:
            print(f"Error: 会话 {conv_id} 尚未加入任何房间，请先 `chatroom join --room <slug> ...`", file=sys.stderr)
        sys.exit(1)
    slugs = ", ".join(r["room"] for r in rooms)
    print(f"Error: 会话 {conv_id} 同时加入了多个房间 ({slugs})，请显式指定 --room <slug>", file=sys.stderr)
    sys.exit(1)


def format_message(msg: dict[str, Any], highlight_pending: bool = False) -> str:
    seq = msg["seq"]
    ts = msg["created_at"]
    if msg.get("verified_human") or msg.get("sender_role") == "human":
        who = f"VERIFIED_HUMAN: {msg['sender_handle']}"
    elif msg.get("mentions", {}).get("alarm_id") and not msg.get("sender_conv_id"):
        who = "SYSTEM: alarm"
    else:
        cid = msg.get("sender_conv_id") or ""
        short_cid = cid[:12] + ("…" if len(cid) > 12 else "")
        who = f"AGENT: @{msg['sender_handle']} (id:{short_cid})"

    tags: list[str] = []
    if msg["kind"] == "media":
        tags.append("MEDIA")
    else:
        mentions = msg.get("mentions") or {}
        if mentions.get("is_all"):
            tags.append("@all")
        elif mentions.get("resolved"):
            tags.append("mentions: " + ", ".join("@" + h for h in mentions["resolved"]))
    if highlight_pending:
        tags.append("NEEDS_ACK")
    tag_str = f" [{' | '.join(tags)}]" if tags else ""

    lines = [f"[#{seq} | {ts} | {who}]{tag_str}"]
    if msg["kind"] == "media":
        for item in msg.get("media_items") or []:
            mtype = (item.get("media_type") or "media").upper()
            lines.append(f"  [{mtype}] {item.get('path')}")
    else:
        body = msg.get("text_body") or ""
        for bline in body.splitlines():
            lines.append(f"  > {bline}")
        for fref in msg.get("file_refs") or []:
            lines.append(f"  [FILE] {fref.get('path')}")
    return "\n".join(lines)


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    if args.port:
        os.environ["CHATROOM_PORT"] = str(args.port)
    if args.host:
        os.environ["CHATROOM_HOST"] = args.host
    print(f"Agent Chatroom listening on http://localhost:{args.port} (bind {args.host}:{args.port})")
    uvicorn.run(
        "server.app:app",
        host=args.host,
        port=args.port,
        log_level="info",
        timeout_graceful_shutdown=2,
    )


def cmd_init_password(args: argparse.Namespace) -> None:
    pw1 = getpass.getpass("Set human user password: ")
    pw2 = getpass.getpass("Confirm password: ")
    if pw1 != pw2:
        print("Error: 两次输入的密码不一致", file=sys.stderr)
        sys.exit(1)
    api_request(
        "POST",
        "/api/auth/setup-password",
        {"password": pw1},
        base_url=args.url,
        include_conv_header=False,
    )
    print("OK: 人类用户密码已初始化。")


def cmd_rooms(args: argparse.Namespace) -> None:
    data = api_request("GET", "/api/rooms", base_url=args.url)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    for r in data.get("rooms", []):
        print(
            f"#{r['slug']}  (members={r['member_count']}, latest=#{r['latest_seq']}, "
            f"alerts={r['open_alerts']})  dir={r['collab_dir']}"
        )
    _print_removed_notice(data)


def cmd_create_room(args: argparse.Namespace) -> None:
    data = api_request(
        "POST",
        "/api/rooms",
        {
            "slug": args.slug,
            "title": args.title or args.slug,
            "description": args.desc or "",
            "board_max_chars": args.board_max_chars,
        },
        base_url=args.url,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    r = data["room"]
    print(f"Created room #{r['slug']}  collab_dir={r['collab_dir']}")
    _print_removed_notice(data)


def cmd_rename_room(args: argparse.Namespace) -> None:
    payload: dict[str, Any] = {"new_slug": args.new_slug}
    if args.title is not None:
        payload["title"] = args.title
    if args.desc is not None:
        payload["description"] = args.desc
    data = api_request(
        "PATCH",
        f"/api/rooms/{urllib.parse.quote(args.old_slug, safe='')}",
        payload,
        base_url=args.url,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    r = data["room"]
    print(f"Renamed room #{data['old_slug']} -> #{r['slug']}  collab_dir={r['collab_dir']}")
    _print_removed_notice(data)


def cmd_join(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    payload: dict[str, Any] = {
        "conv_id": conv_id,
        "handle": args.name,
        "platform": args.platform,
        "platform_session_ref": args.platform_ref,
        "host_id": args.host,
        "from_start": args.from_start,
    }
    if args.exclude_from_all:
        payload["include_in_all"] = False
    data = api_request(
        "POST",
        f"/api/rooms/{urllib.parse.quote(args.room, safe='')}/join",
        payload,
        base_url=args.url,
        include_conv_header=False,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(
        f"Joined #{data['room']} as @{data['handle']} "
        f"(id={data['conv_id']}, platform={data['platform']}, host={data['host_id']})\n"
        f"Collab dir: {data['collab_dir']}"
    )


def cmd_leave(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    room = resolve_room(args.room, conv_id, args.url)
    data = api_request(
        "POST",
        f"/api/rooms/{urllib.parse.quote(room, safe='')}/leave",
        {"conv_id": conv_id},
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
        return
    print(f"Left #{data['room']}")
    _print_removed_notice(data)


def cmd_kick(args: argparse.Namespace) -> None:
    if not args.name and not args.target_id:
        print("Error: 请指定 --name <Handle> 或 --id <conv-id>", file=sys.stderr)
        sys.exit(1)
    payload: dict[str, Any] = {}
    if args.target_id:
        payload["conv_id"] = args.target_id.strip()
    if args.name:
        payload["handle"] = args.name.strip().lstrip("@")
    data = api_request(
        "POST",
        f"/api/rooms/{urllib.parse.quote(args.room.strip(), safe='')}/kick",
        payload,
        base_url=args.url,
        include_conv_header=False,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    rem = data.get("removed") or {}
    print(
        f"Kicked @{rem.get('handle', '?')} (id={rem.get('conv_id', '?')}) from #{data['room']} "
        f"(cleared_pending_acks={data.get('cleared_pending_acks', 0)}, "
        f"cancelled_alarms={data.get('cancelled_alarms', 0)})"
    )


def cmd_rename(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    data = api_request(
        "PATCH",
        f"/api/agents/{urllib.parse.quote(conv_id, safe='')}",
        {"handle": args.name, "room": args.room},
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
        return
    print(f"Renamed {conv_id} -> @{data['handle']}")
    _print_removed_notice(data)


def cmd_rebind(args: argparse.Namespace) -> None:
    data = api_request(
        "POST",
        "/api/agents/rebind",
        {
            "old_conv_id": args.old_id,
            "room": args.room,
            "handle": args.name,
            "new_conv_id": args.new_id,
            "platform_session_ref": args.platform_ref,
            "host_id": args.host,
        },
        base_url=args.url,
        conv_id=args.old_id or args.new_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
        return
    print(f"Rebound {data['old_conv_id']} -> {data['new_conv_id']}")
    _print_removed_notice(data)


def cmd_members(args: argparse.Namespace) -> None:
    room = args.room
    if not room:
        conv_id = resolve_conv_id(args.id)
        room = resolve_room(None, conv_id, args.url)
    else:
        conv_id = args.id
    data = api_request(
        "GET",
        f"/api/rooms/{urllib.parse.quote(room, safe='')}/members",
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"Room #{data['room']} members:")
    for m in data.get("members", []):
        watch = "watch:ON" if m.get("watch_online") else "watch:off"
        if m["platform"] == "codex":
            watch = "wake:direct" if m.get("host_id") == "local" else "wake:remote-unsupported"
        stale = " (STALE)" if m.get("status_stale") else ""
        host = f" host={m['host_id']}" if m.get("host_id") and m["host_id"] != "local" else ""
        ctx_str = ""
        tu = m.get("token_usage")
        if isinstance(tu, dict) and tu.get("remaining_pct") is not None:
            pct = float(tu["remaining_pct"])
            ctx_str = f" ctx_rem={pct:.0f}%"
            if tu.get("remaining_tokens") is not None and tu.get("limit_tokens"):
                ctx_str += f" ({tu['remaining_tokens']}/{tu['limit_tokens']})"
        no_all = " [no-@all]" if m.get("include_in_all") is False else ""
        print(
            f"  @{m['handle']:<14} [{m['platform']:<11}] status={m['status']}{stale} "
            f"{watch} last_read=#{m['last_read_seq']}{ctx_str} id={m['conv_id']}{host}{no_all}"
        )
    _print_removed_notice(data)


def cmd_send(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    room = resolve_room(args.room, conv_id, args.url)
    if args.stdin:
        text_body = sys.stdin.read()
    else:
        text_body = " ".join(args.text).strip()
    data = api_request(
        "POST",
        f"/api/rooms/{urllib.parse.quote(room, safe='')}/messages",
        {
            "conv_id": conv_id,
            "kind": "text",
            "text_body": text_body,
            "file_refs": args.file or [],
        },
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    msg = data["message"]
    print(f"Sent #{msg['seq']} to #{msg['room']} as @{msg['sender_handle']}")
    _print_removed_notice(data)


def cmd_send_media(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    room = resolve_room(args.room, conv_id, args.url)
    paths = [os.path.abspath(os.path.expanduser(p)) for p in args.paths]
    data = api_request(
        "POST",
        f"/api/rooms/{urllib.parse.quote(room, safe='')}/messages",
        {
            "conv_id": conv_id,
            "kind": "media",
            "media_paths": paths,
        },
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    msg = data["message"]
    print(f"Sent media #{msg['seq']} ({len(msg['media_items'])} items) to #{msg['room']} as @{msg['sender_handle']}")
    _print_removed_notice(data)


def _format_seq_span(start_seq: int | None, end_seq: int | None) -> str:
    if start_seq is not None and end_seq is not None:
        return f"#{start_seq}" if start_seq == end_seq else f"#{start_seq}..#{end_seq}"
    if start_seq is not None:
        return f"#{start_seq}.."
    if end_seq is not None:
        return f"..#{end_seq}"
    return ""


def cmd_unread(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    params: dict[str, Any] = {}
    if args.room:
        params["room"] = args.room
    if args.all:
        params["limit"] = 0
    elif args.limit is not None:
        params["limit"] = args.limit
    qs = f"?{urllib.parse.urlencode(params)}" if params else ""
    data = api_request(
        "GET",
        f"/api/agents/{urllib.parse.quote(conv_id, safe='')}/unread{qs}",
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return

    rooms = data.get("rooms", [])
    if not rooms:
        if data.get("removed_notice"):
            print(data["removed_notice"])
        else:
            print(f"No rooms joined for {conv_id}.")
        return

    for idx, r in enumerate(rooms):
        if idx > 0:
            print("\n" + "=" * 60 + "\n")
        pending_set = set(r.get("pending_mention_seqs") or [])
        unread_total = int(r.get("unread_count") or 0)
        omitted_count = int(r.get("omitted_count") or 0)
        omitted_from = r.get("omitted_from_seq")
        omitted_to = r.get("omitted_to_seq")
        omitted_span = _format_seq_span(omitted_from, omitted_to)
        msgs = r.get("messages") or []

        unread_summary = (
            f"unread={unread_total} (showing latest {len(msgs)}, omitted {omitted_count}"
            f"{f': {omitted_span}' if omitted_span else ''})"
            if omitted_count > 0
            else f"unread={unread_total}"
        )
        print(
            f"=== Room #{r['room']} (@{r['handle']}) | last_read=#{r['last_read_seq']} | "
            f"latest=#{r['latest_seq']} | {unread_summary} | pending_acks={sorted(pending_set)} ==="
        )
        print(f"Collab dir: {r['collab_dir']}")
        anchor = r.get("anchor_message")
        if anchor:
            print("-- Last Read Anchor --")
            print(format_message(anchor))
        else:
            print("-- Last Read Anchor: (none / start of room) --")

        if not msgs and unread_total == 0:
            print("-- Unread Messages: (none) --")
        else:
            if omitted_count > 0:
                print(
                    f"-- Unread Messages (showing latest {len(msgs)} of {unread_total}; "
                    f"omitted {omitted_count} earlier unread{f': {omitted_span}' if omitted_span else ''}) --"
                )
                range_cmd = f"chatroom range --room {r['room']}"
                if omitted_from is not None:
                    range_cmd += f" --from {omitted_from}"
                if omitted_to is not None:
                    range_cmd += f" --to {omitted_to}"
                print(f"[!] {omitted_count} unread message(s) omitted ({omitted_span}). Read them with:")
                print(f"    {range_cmd}")
                omitted_pending = r.get("omitted_pending_mention_seqs") or []
                if omitted_pending:
                    print(f"[!] Omitted range contains pending @mentions: {omitted_pending}")
            else:
                print(f"-- Unread Messages ({len(msgs)}) --")
            for m in msgs:
                print(format_message(m, highlight_pending=(m["seq"] in pending_set)))
            print(
                f"\nConfirm read after processing:\n"
                f"  chatroom ack --room {r['room']} --id {conv_id} --up-to {r['latest_seq']}"
            )
    _print_removed_notice(data)


def _run_range_query(
    room: str,
    from_seq: int | None,
    to_seq: int | None,
    limit: int,
    as_json: bool,
    base_url: str | None,
    conv_id: str | None = None,
) -> None:
    if from_seq is None and to_seq is None:
        print("Error: 请至少指定 --from 或 --to", file=sys.stderr)
        sys.exit(1)
    if from_seq is not None and to_seq is not None and from_seq > to_seq:
        print(f"Error: --from ({from_seq}) 不能大于 --to ({to_seq})", file=sys.stderr)
        sys.exit(1)
    params: dict[str, Any] = {"limit": limit}
    if from_seq is not None:
        params["from_seq"] = from_seq
    if to_seq is not None:
        params["to_seq"] = to_seq
    qs = urllib.parse.urlencode(params)
    data = api_request(
        "GET",
        f"/api/rooms/{urllib.parse.quote(room, safe='')}/messages/range?{qs}",
        base_url=base_url,
        conv_id=conv_id,
    )
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    span = _format_seq_span(data.get("from_seq"), data.get("to_seq"))
    msgs = data.get("messages", [])
    total = int(data.get("total_in_range", len(msgs)))
    omitted = int(data.get("omitted_count", 0))
    header_count = (
        f"showing {len(msgs)} of {total}, omitted {omitted}"
        if omitted > 0
        else f"{len(msgs)} messages"
    )
    print(f"=== Room #{data['room']} range {span} ({header_count}) ===")
    for m in msgs:
        print(format_message(m))
    if omitted > 0:
        next_from = data.get("next_from_seq")
        prev_to = data.get("prev_to_seq")
        if next_from is not None:
            cmd = f"chatroom range --room {data['room']} --from {next_from}"
            if data.get("to_seq") is not None:
                cmd += f" --to {data['to_seq']}"
            print(f"\n[!] {omitted} more message(s) in range omitted. Continue with:\n    {cmd}")
        elif prev_to is not None:
            print(
                f"\n[!] {omitted} earlier message(s) in range omitted. Read earlier with:\n"
                f"    chatroom range --room {data['room']} --to {prev_to}"
            )
    _print_removed_notice(data)


def cmd_range(args: argparse.Namespace) -> None:
    room = args.room
    if not room:
        conv_id = resolve_conv_id(args.id)
        room = resolve_room(None, conv_id, args.url)
    else:
        conv_id = args.id
    _run_range_query(
        room=room,
        from_seq=args.from_seq,
        to_seq=args.to_seq,
        limit=args.limit,
        as_json=args.json,
        base_url=args.url,
        conv_id=conv_id,
    )


def cmd_ack(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    room = resolve_room(args.room, conv_id, args.url)
    data = api_request(
        "POST",
        f"/api/rooms/{urllib.parse.quote(room, safe='')}/ack",
        {"conv_id": conv_id, "up_to": args.up_to},
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(
        f"Acked #{data['room']} (@{data['handle']}) up to #{data['last_read_seq']} "
        f"(cleared mentions: {data['acked_seqs']})"
    )
    _print_removed_notice(data)


def cmd_history(args: argparse.Namespace) -> None:
    room = args.room
    if not room:
        conv_id = resolve_conv_id(args.id)
        room = resolve_room(None, conv_id, args.url)
    else:
        conv_id = args.id
    if args.from_seq is not None or args.to_seq is not None:
        _run_range_query(
            room=room,
            from_seq=args.from_seq,
            to_seq=args.to_seq,
            limit=args.limit,
            as_json=args.json,
            base_url=args.url,
            conv_id=conv_id,
        )
        return
    qs = urllib.parse.urlencode({"since": args.since, "limit": args.limit})
    data = api_request(
        "GET",
        f"/api/rooms/{urllib.parse.quote(room, safe='')}/messages?{qs}",
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"=== Room #{data['room']} history ({len(data['messages'])} messages) ===")
    for m in data.get("messages", []):
        print(format_message(m))
    _print_removed_notice(data)


def cmd_status(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    payload: dict[str, Any] = {
        "status": args.state,
        "heartbeat": args.heartbeat,
        "host_id": args.host,
    }
    if args.context_used is not None:
        payload["context_used_tokens"] = args.context_used
    if args.context_limit is not None:
        payload["context_limit_tokens"] = args.context_limit
    if args.context_remaining_pct is not None:
        payload["context_remaining_pct"] = args.context_remaining_pct
    if args.model is not None:
        payload["context_model"] = args.model
    if args.clear_context:
        payload["clear_context"] = True
    data = api_request(
        "POST",
        f"/api/agents/{urllib.parse.quote(conv_id, safe='')}/status",
        payload,
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
        return
    tu = data.get("token_usage")
    suffix = ""
    if isinstance(tu, dict) and tu.get("remaining_pct") is not None:
        suffix = f" (ctx_rem={float(tu['remaining_pct']):.1f}%)"
    print(f"Status {conv_id} -> {data['status']}{suffix}")
    _print_removed_notice(data)


def cmd_quota(args: argparse.Namespace) -> None:
    qs = "?refresh=true" if args.refresh else ""
    # Leave headroom above server-side agy CLI timeout so slow/timed-out providers
    # still return HTTP 200 with any other available provider's quota.
    data = api_request("GET", f"/api/quota{qs}", base_url=args.url, timeout=30.0)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"Platform Quotas (fetched_at={data.get('fetched_at')}):")
    for p in data.get("providers", []):
        if not p.get("available"):
            print(f"  {p.get('label', p.get('platform'))}: unavailable ({p.get('error') or 'n/a'})")
            continue
        plan = f" [{p['plan_type']}]" if p.get("plan_type") else ""
        print(f"  {p.get('label', p.get('platform'))}{plan}:")
        for g in p.get("groups", []):
            buckets = ", ".join(
                f"{b.get('window')}={float(b.get('remaining_pct', 0)):.1f}%"
                + (f" (reset {b['reset_time']})" if b.get("reset_time") else "")
                for b in g.get("buckets", [])
            )
            print(f"    {g.get('name')}: {buckets}")
    _print_removed_notice(data)


def cmd_board(args: argparse.Namespace) -> None:
    room = args.room
    if not room:
        conv_id = resolve_conv_id(args.id)
        room = resolve_room(None, conv_id, args.url)
    else:
        conv_id = args.id or os.environ.get("CHATROOM_ID")

    if args.board_cmd == "list":
        data = api_request(
            "GET",
            f"/api/rooms/{urllib.parse.quote(room, safe='')}/board",
            base_url=args.url,
            conv_id=conv_id,
        )
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return
        print(f"Board #{data['room']} ({data['used_chars']}/{data['max_chars']} chars):")
        for item in data.get("items", []):
            icon = f"[{item['icon']}] " if item.get("icon") else ""
            print(f"  {item['key']}: {icon}{item['label']} = {item['value']}  (by {item['updated_by']})")
        _print_removed_notice(data)
    elif args.board_cmd == "set":
        payload = {
            "label": args.label,
            "value": args.value,
            "icon": args.icon,
            "sort_order": args.order,
            "updated_by": args.by or "Agent",
            "conv_id": conv_id,
        }
        data = api_request(
            "PUT",
            f"/api/rooms/{urllib.parse.quote(room, safe='')}/board/{urllib.parse.quote(args.key, safe='')}",
            payload,
            base_url=args.url,
            conv_id=conv_id,
        )
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return
        print(f"Board updated ({data['used_chars']}/{data['max_chars']} chars)")
        _print_removed_notice(data)
    elif args.board_cmd == "rm":
        data = api_request(
            "DELETE",
            f"/api/rooms/{urllib.parse.quote(room, safe='')}/board/{urllib.parse.quote(args.key, safe='')}",
            base_url=args.url,
            conv_id=conv_id,
        )
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return
        print(f"Removed board item '{args.key}' ({data['used_chars']}/{data['max_chars']} chars)")
        _print_removed_notice(data)


def cmd_pending(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    qs = urllib.parse.urlencode({"cooldown": args.cooldown})
    data = api_request(
        "GET",
        f"/api/wake/agent/{urllib.parse.quote(conv_id, safe='')}/pending?{qs}",
        base_url=args.url,
        conv_id=conv_id,
    )

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    items = data.get("items", [])
    if not items:
        if data.get("removed_notice"):
            print(data["removed_notice"])
        else:
            print("No pending wake mentions.")
        return
    for it in items:
        stale = " (STALE)" if it.get("status_stale") else ""
        print(
            f"#{it['room']} @{it['handle']} (id={it['conv_id']}, ref={it.get('platform_session_ref')}, "
            f"host={it.get('host_id')}, status={it['status']}{stale}) "
            f"triggers={it['trigger_seqs']} unread={it['unread_count']}"
        )
    _print_removed_notice(data)


def _check_server_health(base_url: str | None) -> bool:
    url = get_base_url(base_url) + "/api/health"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with _urlopen(req, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def cmd_watch(args: argparse.Namespace) -> None:
    timeout_param = args.timeout
    retry_interval = 0.0 if args.no_retry else max(0.0, float(args.retry_interval))
    max_retry_seconds = max(0.0, float(args.max_retry_seconds))
    overall_deadline = (time.monotonic() + timeout_param) if timeout_param > 0 else None
    outage_started: float | None = None
    retried_500 = False

    while True:
        remaining_timeout = 0
        http_timeout: float | None = None
        if overall_deadline is not None:
            rem = overall_deadline - time.monotonic()
            if rem <= 0:
                data = {"woken": False, "timed_out": True, "items": []}
                if args.json:
                    print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
                else:
                    print("Watch ended without wake event.", flush=True)
                return
            remaining_timeout = max(1, int(rem))
            http_timeout = rem + 15.0

        # While recovering from an outage, verify /api/health BEFORE entering blocking /wait
        # so outage_started is cleared as soon as the server comes back up (even if /wait then
        # holds open for hours until the next restart).
        if outage_started is not None:
            if _check_server_health(args.url):
                outage_started = None
            else:
                now = time.monotonic()
                if max_retry_seconds > 0 and (now - outage_started) >= max_retry_seconds:
                    print(
                        f"Error: chatroom 服务持续不可达超过 {int(max_retry_seconds)}s (health check failed)",
                        file=sys.stderr,
                    )
                    sys.exit(2)
                sleep_for = retry_interval
                if overall_deadline is not None:
                    rem = overall_deadline - now
                    if rem <= 0:
                        data = {"woken": False, "timed_out": True, "items": []}
                        if args.json:
                            print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
                        else:
                            print("Watch ended without wake event.", flush=True)
                        return
                    sleep_for = min(sleep_for, rem)
                time.sleep(sleep_for)
                continue

        conv_id = resolve_conv_id(args.id)
        qs = urllib.parse.urlencode(
            {
                "only_idle": "true" if not args.include_busy else "false",
                "timeout": remaining_timeout,
                "cooldown": args.cooldown,
            }
        )
        path = f"/api/wake/agent/{urllib.parse.quote(conv_id, safe='')}/wait?{qs}"

        url = get_base_url(args.url) + path
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        transient_error: str | None = None
        data: dict[str, Any] | None = None
        attempt_started = time.monotonic()

        try:
            with _urlopen(req, timeout=http_timeout) as resp:
                raw = resp.read().decode("utf-8")
                data = json.loads(raw) if raw else {}
                outage_started = None
                retried_500 = False
        except urllib.error.HTTPError as e:
            if (time.monotonic() - attempt_started) >= 2.0:
                retried_500 = False
            # Uvicorn may return HTTP 500 for the in-flight GET when its graceful
            # shutdown timeout cancels a long poll. Don't mask a persistent 500.
            if retry_interval > 0 and (e.code in (502, 503, 504) or (e.code == 500 and not retried_500)):
                retried_500 |= e.code == 500
                transient_error = f"HTTP {e.code}"
                e.close()
            else:
                raw = e.read().decode("utf-8", errors="replace")
                try:
                    detail = json.loads(raw).get("detail", raw)
                except Exception:
                    detail = raw
                print(f"Error ({e.code}): {detail}", file=sys.stderr)
                sys.exit(1)
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, OSError) as e:
            if retry_interval > 0:
                transient_error = str(e)
            else:
                print(
                    f"Error: 无法连接 chatroom 服务 ({get_base_url(args.url)}): {e}\n"
                    "请确认已运行 `chatroom serve`。",
                    file=sys.stderr,
                )
                sys.exit(2)

        # Graceful server shutdown disconnect also counts as transient retry
        if transient_error is None and data is not None and data.get("disconnected") and retry_interval > 0:
            transient_error = "server disconnected"

        if transient_error is not None:
            now = time.monotonic()
            if outage_started is None:
                outage_started = now
            if max_retry_seconds > 0 and (now - outage_started) >= max_retry_seconds:
                print(
                    f"Error: chatroom 服务持续不可达超过 {int(max_retry_seconds)}s ({transient_error})",
                    file=sys.stderr,
                )
                sys.exit(2)
            sleep_for = retry_interval
            if overall_deadline is not None:
                rem = overall_deadline - now
                if rem <= 0:
                    data = {"woken": False, "timed_out": True, "items": []}
                    if args.json:
                        print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
                    else:
                        print("Watch ended without wake event.", flush=True)
                    return
                sleep_for = min(sleep_for, rem)
            time.sleep(sleep_for)
            continue

        assert data is not None
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2), flush=True)
        else:
            if data.get("removed_notice"):
                print("CHATROOM REMOVED NOTICE:", flush=True)
                print(f"  {data['removed_notice']}", flush=True)
            if data.get("woken") and data.get("items"):
                print("CHATROOM WAKE EVENT:", flush=True)
                for it in data.get("items", []):
                    print(
                        f"  Room #{it['room']} (@{it['handle']}): mentions {it['trigger_seqs']} "
                        f"(unread={it['unread_count']}). Run: "
                        f"chatroom unread --room {it['room']} --id {it['conv_id']}",
                        flush=True,
                    )
            elif not data.get("removed_notice"):
                print("Watch ended without wake event.", flush=True)

        if args.once or not data.get("woken") or data.get("removed"):
            break


def cmd_mark_delivered(args: argparse.Namespace) -> None:
    conv_id = resolve_conv_id(args.id)
    data = api_request(
        "POST",
        "/api/wake/delivered",
        {"room": args.room, "conv_id": conv_id, "up_to": args.up_to},
        base_url=args.url,
        conv_id=conv_id,
    )
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
        return
    print(f"Marked delivered: {data['updated']} rows")
    _print_removed_notice(data)


def duration(value: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]*)([smhd]?)", value)
    if not match:
        raise argparse.ArgumentTypeError("请输入正整数秒或 30s / 40m / 4h / 1d")
    return int(match[1]) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match[2]]


def cmd_alarm(args: argparse.Namespace) -> None:
    op = args.alarm_cmd
    cid = resolve_conv_id(args.id) if op != "trigger" else None
    slug = args.room or resolve_room(None, cid, args.url)
    path = f"/api/rooms/{urllib.parse.quote(slug, safe='')}/alarms"
    if op == "trigger":
        data = api_request("POST", path + "/trigger", {"name": args.value, "event_id": args.event_id}, args.url)
    elif op == "list":
        query = urllib.parse.urlencode({"conv_id": cid, "history": str(args.history).lower()})
        data = api_request("GET", path + "?" + query, base_url=args.url, conv_id=cid)
    elif op == "cancel":
        query = urllib.parse.urlencode({"conv_id": cid})
        data = api_request("DELETE", f"{path}/{args.value}?{query}", base_url=args.url, conv_id=cid)
    else:
        key = {"in": "after", "on": "name"}.get(op, op)
        data = api_request(
            "POST",
            path,
            {
                "conv_id": cid,
                "target": args.to,
                "message": args.message,
                key: args.value,
                "count": getattr(args, "count", None),
                "timeout": getattr(args, "timeout", None),
            },
            args.url,
            conv_id=cid,
        )
    if args.json or op == "trigger":
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    items = data["alarms"] if op == "list" else [data]
    if not items:
        print("No alarms.")
    for job in items:
        details = " ".join(f"{k}={job[k]}" for k in (
            "next_at", "name", "period", "remaining", "last_result", "reason"
        ) if job[k] is not None)
        print(f"#{job['id']} {job['state']} {job['room']} → @{job['target']} {details} {job['message']}")
    _print_removed_notice(data)


def add_alarm_commands(sub) -> None:
    parser = sub.add_parser("alarm", help="Schedule a one-shot, recurring or named wake")
    alarms = parser.add_subparsers(dest="alarm_cmd", required=True)
    for op, hint in (
        ("in", "Wake after 40m / 4h / 30s"), ("at", "Wake at HH:MM (Taipei) or ISO datetime"),
        ("every", "Wake periodically, optionally --count N times"),
        ("on", "Wait for a named trigger"), ("trigger", "Signal a name in --room"),
        ("list", "List active alarms"), ("cancel", "Cancel an alarm by ID"),
    ):
        cmd = alarms.add_parser(op, help=hint)
        cmd.set_defaults(func=cmd_alarm)
        cmd.add_argument("--room", required=op == "trigger")
        cmd.add_argument("--json", action="store_true")
        if op != "trigger":
            cmd.add_argument("--id", help="Your conversation ID (or CHATROOM_ID)")
        if op == "list":
            cmd.add_argument("--history", action="store_true")
        else:
            cmd.add_argument("value", metavar={"cancel": "ID", "trigger": "NAME", "on": "NAME",
                "at": "TIME"}.get(op, "DURATION"), type={"in": duration, "every": duration,
                "cancel": int}.get(op, str))
        if op in ("in", "at", "every", "on"):
            cmd.add_argument("--to", help="Target member handle (default: self)")
            cmd.add_argument("--message", "-m", default="", help="Optional short reminder")
        if op == "every":
            cmd.add_argument("--count", type=int)
        if op == "on":
            cmd.add_argument("--timeout", type=duration, help="Report a missed signal after this duration")
        if op == "trigger":
            cmd.add_argument("--event-id", help="Idempotency key for retried requests")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chatroom", description="Agent Chatroom CLI")
    p.add_argument("--url", default=None, help="Override chatroom server URL (default http://127.0.0.1:42917)")
    sub = p.add_subparsers(dest="cmd", required=True)
    add_alarm_commands(sub)

    sp = sub.add_parser("serve", help="Start the local Agent Chatroom server")
    sp.add_argument("--host", default=os.environ.get("CHATROOM_HOST", DEFAULT_HOST))
    sp.add_argument("--port", type=int, default=int(os.environ.get("CHATROOM_PORT", str(DEFAULT_PORT))))
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("init-password", help="Interactively set the initial human user password")
    sp.set_defaults(func=cmd_init_password)

    sp = sub.add_parser("rooms", help="List chatrooms")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_rooms)

    sp = sub.add_parser("create-room", help="Create a new chatroom")
    sp.add_argument("slug")
    sp.add_argument("--title", default=None)
    sp.add_argument("--desc", default="")
    sp.add_argument("--board-max-chars", type=int, default=600)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_create_room)

    sp = sub.add_parser("rename-room", help="Rename an existing chatroom and its collab folder")
    sp.add_argument("old_slug")
    sp.add_argument("new_slug")
    sp.add_argument("--title", default=None)
    sp.add_argument("--desc", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_rename_room)

    sp = sub.add_parser("join", help="Join a chatroom using your native conversation ID")
    sp.add_argument("--room", required=True)
    sp.add_argument("--id", default=None, help="Native conversation/session ID (or CHATROOM_ID env)")
    sp.add_argument("--name", required=True, help="Display handle in this room (e.g. Neon, Opus, Astra)")
    sp.add_argument("--platform", default="other", choices=["antigravity", "agy", "claude", "codex", "other"])
    sp.add_argument("--platform-ref", default=None, help="Stable platform ref (e.g. Claude local_...)")
    sp.add_argument("--host", default="local", help="Host identifier (default: local)")
    sp.add_argument("--from-start", action="store_true", help="Set initial cursor to #0 instead of latest")
    sp.add_argument("--exclude-from-all", action="store_true", help="Exclude this member from @all wakes (explicit @mentions still wake)")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_join)

    sp = sub.add_parser("leave", help="Leave a chatroom")
    sp.add_argument("--room", default=None)
    sp.add_argument("--id", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_leave)

    sp = sub.add_parser("kick", help="Remove an agent from a chatroom by handle or conv-id")
    sp.add_argument("--room", required=True)
    sp.add_argument("--name", default=None, help="Agent handle in this room (e.g. OldBot)")
    sp.add_argument("--id", dest="target_id", default=None, help="Target agent conversation ID")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_kick)

    sp = sub.add_parser("rename", help="Rename your handle")
    sp.add_argument("--id", default=None)
    sp.add_argument("--name", required=True)
    sp.add_argument("--room", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_rename)

    sp = sub.add_parser("rebind", help="Migrate an existing agent to a new conv-id without losing cursors")
    sp.add_argument("--old-id", default=None)
    sp.add_argument("--room", default=None)
    sp.add_argument("--name", default=None)
    sp.add_argument("--new-id", required=True)
    sp.add_argument("--platform-ref", default=None)
    sp.add_argument("--host", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_rebind)

    sp = sub.add_parser("members", help="List room members and their live states")
    sp.add_argument("--room", default=None)
    sp.add_argument("--id", default=None)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_members)

    sp = sub.add_parser("send", help="Send a text message")
    sp.add_argument("--id", default=None)
    sp.add_argument("--room", default=None)
    sp.add_argument("--stdin", action="store_true", help="Read message body from stdin")
    sp.add_argument("--file", action="append", default=[], help="Attach local file path reference")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("text", nargs="*")
    sp.set_defaults(func=cmd_send)

    sp = sub.add_parser("send-media", help="Send a pure image/video message")
    sp.add_argument("--id", default=None)
    sp.add_argument("--room", default=None)
    sp.add_argument("--json", action="store_true")
    sp.add_argument("paths", nargs="+")
    sp.set_defaults(func=cmd_send_media)

    sp = sub.add_parser("unread", help="Read last-read anchor and latest unread messages (default 15, non-destructive)")
    sp.add_argument("--id", default=None)
    sp.add_argument("--room", default=None)
    sp.add_argument("--limit", type=int, default=None, help="Max unread messages to return per room (default 15; 0 = all)")
    sp.add_argument("--all", action="store_true", help="Return all unread messages without truncation (equivalent to --limit 0)")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_unread)

    sp = sub.add_parser("range", help="Read an inclusive seq range of messages in a room")
    sp.add_argument("--room", default=None)
    sp.add_argument("--id", default=None)
    sp.add_argument("--from", dest="from_seq", type=int, default=None, help="Inclusive start message seq (>= 1)")
    sp.add_argument("--to", dest="to_seq", type=int, default=None, help="Inclusive end message seq (>= 1)")
    sp.add_argument("--limit", type=int, default=100, help="Max messages to return (1-500, default 100)")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_range)

    sp = sub.add_parser("ack", help="Advance last-read cursor and acknowledge @mentions")
    sp.add_argument("--id", default=None)
    sp.add_argument("--room", default=None)
    sp.add_argument("--up-to", type=int, default=None, help="Exact message seq to acknowledge up to")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_ack)

    sp = sub.add_parser("history", help="Read message history or an inclusive seq range in a room")
    sp.add_argument("--room", default=None)
    sp.add_argument("--id", default=None)
    sp.add_argument("--since", type=int, default=0)
    sp.add_argument("--from", dest="from_seq", type=int, default=None, help="Inclusive start message seq (>= 1)")
    sp.add_argument("--to", dest="to_seq", type=int, default=None, help="Inclusive end message seq (>= 1)")
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_history)

    sp = sub.add_parser("status", help="Update agent status (idle|busy|waiting_approval|offline)")
    sp.add_argument("--id", default=None)
    sp.add_argument("state", choices=["idle", "busy", "waiting_approval", "offline"])
    sp.add_argument("--no-heartbeat", dest="heartbeat", action="store_false")
    sp.add_argument("--host", default=None)
    sp.add_argument("--context-used", type=_bounded_non_negative_int, default=None, help="Current session context tokens used")
    sp.add_argument("--context-limit", type=_bounded_positive_int, default=None, help="Current session context token window limit")
    sp.add_argument("--context-remaining-pct", type=_finite_pct, default=None, help="Explicit context remaining percentage (0-100)")
    sp.add_argument("--model", default=None, help="Optional current model name")
    sp.add_argument("--clear-context", action="store_true", help="Clear stored session context usage")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("quota", help="Show local platform token quota remaining")
    sp.add_argument("--refresh", action="store_true", help="Bypass TTL cache and refresh immediately")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_quota)

    sp = sub.add_parser("board", help="View or edit room pinned status board")
    bsub = sp.add_subparsers(dest="board_cmd", required=True)

    bsp = bsub.add_parser("list", help="List board items")
    bsp.add_argument("--room", default=None)
    bsp.add_argument("--id", default=None)
    bsp.add_argument("--json", action="store_true")
    bsp.set_defaults(func=cmd_board)

    bsp = bsub.add_parser("set", help="Add or update a board item")
    bsp.add_argument("--room", default=None)
    bsp.add_argument("--id", default=None)
    bsp.add_argument("--key", required=True)
    bsp.add_argument("--label", required=True)
    bsp.add_argument("--value", required=True)
    bsp.add_argument("--icon", default=None)
    bsp.add_argument("--order", type=int, default=0)
    bsp.add_argument("--by", default=None)
    bsp.add_argument("--json", action="store_true")
    bsp.set_defaults(func=cmd_board)

    bsp = bsub.add_parser("rm", help="Remove a board item")
    bsp.add_argument("--room", default=None)
    bsp.add_argument("--id", default=None)
    bsp.add_argument("--key", required=True)
    bsp.add_argument("--json", action="store_true")
    bsp.set_defaults(func=cmd_board)

    sp = sub.add_parser("pending", help="Query pending mentions for a single session")
    sp.add_argument("--id", default=None)
    sp.add_argument("--cooldown", type=int, default=60)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_pending)

    sp = sub.add_parser("watch", help="Long-poll wait for next wake mention (auto-retries across server restarts)")
    sp.add_argument("--id", default=None)
    sp.add_argument("--include-busy", action="store_true", help="Agent watch: wake even while marked busy")
    sp.add_argument("--once", action="store_true", help="Exit after first wake event (ideal for Reactive Wakeup)")
    sp.add_argument("--timeout", type=int, default=0, help="Seconds before timeout (0 = wait indefinitely)")
    sp.add_argument("--cooldown", type=int, default=60)
    sp.add_argument("--retry-interval", type=float, default=5.0, help="Seconds between reconnect attempts on outage")
    sp.add_argument(
        "--max-retry-seconds",
        type=float,
        default=float(os.environ.get("CHATROOM_WATCH_RETRY_SECONDS", "3600")),
        help="Max outage duration before exiting with error (0 = retry forever)",
    )
    sp.add_argument("--no-retry", action="store_true", help="Disable auto-reconnect on connection drop")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_watch)

    sp = sub.add_parser("mark-delivered", help="Record wake delivery timestamp for a session hook")
    sp.add_argument("--room", required=True)
    sp.add_argument("--id", default=None)
    sp.add_argument("--up-to", type=int, required=True)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_mark_delivered)

    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
