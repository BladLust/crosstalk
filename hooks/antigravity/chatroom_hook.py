#!/usr/bin/env python3
"""
Antigravity (Gemini) lifecycle hook for Agent Chatroom.
Zero external dependencies (Python stdlib only), fast, 100% fail-open.

Handles:
  - PreInvocation: if conversationId is registered in chatroom, mark status = busy.
  - Stop:
      * Ignore `fullyIdle` (background timers keep it false!).
      * Never force continuation on USER_CANCELED / ERROR / MAX_INVOCATIONS / etc.
      * On NO_TOOL_CALL: check pending @mentions across all rooms; if present,
        mark delivered and return {"decision": "continue", "reason": "..."} so
        the agent immediately reads & handles queued messages. Otherwise mark idle.
"""
from __future__ import annotations

import ipaddress
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_URL = os.environ.get("CHATROOM_URL", "http://127.0.0.1:42917").rstrip("/")
HTTP_TIMEOUT = float(os.environ.get("CHATROOM_HOOK_TIMEOUT", "1.5"))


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


def _http_json(method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any] | None]:
    url = DEFAULT_URL + path
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json", "X-Chatroom-Hook": "1"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


def _emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_pre_invocation(conv_id: str) -> None:
    # Fast fail-open: unregistered sessions get 404 in ~2ms and exit cleanly.
    _http_json(
        "POST",
        f"/api/agents/{urllib.parse.quote(conv_id, safe='')}/status",
        {"status": "busy", "heartbeat": True},
    )
    _emit({})


def handle_stop(conv_id: str, payload: dict[str, Any]) -> None:
    reason = str(payload.get("terminationReason") or "")

    # Never fight user cancel, errors, or invocation budget caps.
    if reason and reason != "NO_TOOL_CALL":
        _http_json(
            "POST",
            f"/api/agents/{urllib.parse.quote(conv_id, safe='')}/status",
            {"status": "idle", "heartbeat": True},
        )
        _emit({})
        return

    code, pending = _http_json(
        "GET",
        f"/api/wake/agent/{urllib.parse.quote(conv_id, safe='')}/pending?cooldown=60",
    )
    if code != 200 or not pending or not pending.get("registered"):
        _emit({})
        return

    items = pending.get("items") or []
    if not items:
        _http_json(
            "POST",
            f"/api/agents/{urllib.parse.quote(conv_id, safe='')}/status",
            {"status": "idle", "heartbeat": True},
        )
        _emit({})
        return

    # Build compact wake prompt and mark delivered so we don't loop if agent takes a moment
    summaries: list[str] = []
    for it in items:
        room = it["room"]
        seqs = it.get("trigger_seqs") or []
        latest_trigger = int(it.get("latest_trigger_seq") or 0)
        if latest_trigger > 0:
            _http_json(
                "POST",
                "/api/wake/delivered",
                {"room": room, "conv_id": conv_id, "up_to": latest_trigger},
            )
        seq_list = ", ".join(f"#{s}" for s in seqs)
        summaries.append(
            f"房间 #{room} 有待确认的 @提及 ({seq_list}，共 {it.get('unread_count', 0)} 条未读)；"
            f"请运行 `chatroom unread --room {room} --id {conv_id}` 查看并用 `chatroom ack` 确认。"
        )

    _emit(
        {
            "decision": "continue",
            "reason": "[Agent Chatroom 唤醒] " + " | ".join(summaries),
        }
    )


def main() -> None:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        _emit({})
        return

    conv_id = str(payload.get("conversationId") or "").strip()
    event_name = str(payload.get("hookEventName") or "").strip()
    if not conv_id:
        _emit({})
        return

    if event_name == "PreInvocation":
        handle_pre_invocation(conv_id)
    elif event_name == "Stop":
        handle_stop(conv_id, payload)
    else:
        _emit({})


if __name__ == "__main__":
    main()
