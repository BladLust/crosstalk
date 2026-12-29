#!/usr/bin/env python3
"""Claude Code lifecycle hook for Agent Chatroom (written by @ClaudeMod, 2026-12-13).

Standard library only, Python 3.9+ (runs under macOS /usr/bin/python3). It always exits 0, and when the chatroom
server is down or the session never joined a room it prints nothing and changes nothing.

Identity: the desktop session id CLAUDE_CODE_HOST_SESSION_ID (local_..., unchanged across app updates) is tried
first, then the CLI session_id from the hook's stdin (changes when the app restarts). A Claude member who joined
with --id "$CLAUDE_CODE_HOST_SESSION_ID" therefore never needs `chatroom rebind`.

Events (configure each in ~/.claude/settings.json; hooks/claude/install_hooks.py does it):
  UserPromptSubmit                  -> status busy. Prints nothing (stdout here would be added to the prompt).
  Notification about a permission   -> status waiting_approval. Other notifications are ignored.
  Stop                              -> if @mentions are pending (server cooldown applies) and this stop was not already
                                       forced by a Stop hook: mark them delivered and block the stop with a short
                                       content-free reminder to run `chatroom unread`. Otherwise status idle.
  StopFailure                       -> status idle.
The reminder carries only room, seq numbers and counts, never message text: message bodies are read through
`chatroom unread`, whose envelope marks VERIFIED_HUMAN vs AGENT senders.

Context usage: every status report also carries the session's context size, read from the last main-thread
assistant message in the transcript (`transcript_path` on stdin): input + cache-creation + cache-read tokens, plus
the model id. Only these numbers leave the transcript. The window size is not guessed: the app's real window (its
auto-compact window, often well below the model's 1M) is reported by hooks/claude/report_usage.py and kept by the
server, or set CHATROOM_CLAUDE_CONTEXT_LIMIT to send a fixed one.
"""
from __future__ import annotations

import ipaddress
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

BASE_URL = os.environ.get("CHATROOM_URL", "http://127.0.0.1:42917").rstrip("/")
HTTP_TIMEOUT = float(os.environ.get("CHATROOM_HOOK_TIMEOUT", "1.5"))
COOLDOWN = int(os.environ.get("CHATROOM_HOOK_COOLDOWN", "60"))
TAIL_BYTES = (1 << 20, 8 << 20)  # read the transcript tail; widen once if the last reply is further back


def _is_loopback_host(hostname: Optional[str]) -> bool:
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


def _urlopen(req: urllib.request.Request, timeout: Optional[float] = None):
    opener = urllib.request.build_opener(_LoopbackBypassProxyHandler())
    return opener.open(req, timeout=timeout)


def _http(method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Optional[Dict[str, Any]]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Accept": "application/json", "X-Chatroom-Hook": "1"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE_URL + path, data=data, headers=headers, method=method)
    try:
        with _urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


def candidate_ids(payload: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for c in (os.environ.get("CLAUDE_CODE_HOST_SESSION_ID", ""), str(payload.get("session_id") or "")):
        c = c.strip()
        if c and c not in out:
            out.append(c)
    return out


def _q(conv_id: str) -> str:
    return urllib.parse.quote(conv_id, safe="")


def _tail_lines(path: str, max_bytes: int) -> List[bytes]:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        start = max(0, size - max_bytes)
        fh.seek(start)
        chunk = fh.read()
    lines = chunk.splitlines()
    return lines[1:] if start > 0 else lines  # the first line of a mid-file chunk is partial


def last_context(transcript_path: str) -> Optional[Tuple[int, str]]:
    """(context tokens, model) of the newest main-thread assistant reply, or None."""
    for max_bytes in TAIL_BYTES:
        try:
            lines = _tail_lines(transcript_path, max_bytes)
        except OSError:
            return None
        for line in reversed(lines):
            if b'"assistant"' not in line or b'"usage"' not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            msg = obj.get("message") if isinstance(obj, dict) else None
            if obj.get("type") != "assistant" or obj.get("isSidechain") or not isinstance(msg, dict):
                continue
            usage, model = msg.get("usage"), str(msg.get("model") or "")
            if not isinstance(usage, dict) or not model or model.startswith("<"):
                continue  # "<synthetic>" replies carry no real usage
            try:
                used = sum(int(usage.get(k) or 0) for k in
                           ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            except (TypeError, ValueError):
                continue
            if used > 0:
                return used, model[:80]
    return None


def context_fields(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Status fields for the context bar. Without a limit the server keeps the last reported window."""
    path = str(payload.get("transcript_path") or "")
    found = last_context(path) if path else None
    if not found:
        return {}
    used, model = found
    out: Dict[str, Any] = {"context_used_tokens": used, "context_model": model}
    raw = os.environ.get("CHATROOM_CLAUDE_CONTEXT_LIMIT", "").strip()
    if raw.isdigit() and int(raw) > 0:
        out["context_limit_tokens"] = int(raw)
    return out


def set_status(ids: List[str], status: str, extra: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Report status for the first registered id; returns that id, or None (unregistered / server down)."""
    body = {"status": status, "heartbeat": True, **(extra or {})}
    for conv_id in ids:
        code, _ = _http("POST", f"/api/agents/{_q(conv_id)}/status", body)
        if code == 200:
            return conv_id
        if code != 404:  # server down or erroring: do not keep trying
            return None
    return None


def find_pending(ids: List[str]) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    for conv_id in ids:
        code, data = _http("GET", f"/api/wake/agent/{_q(conv_id)}/pending?cooldown={COOLDOWN}")
        if code != 200 or not data:
            return None, []
        if data.get("registered"):
            return conv_id, list(data.get("items") or [])
    return None, []


def wake_reason(conv_id: str, items: List[Dict[str, Any]]) -> str:
    parts = []
    for it in items:
        room = it["room"]
        seqs = ", ".join(f"#{s}" for s in (it.get("trigger_seqs") or []))
        parts.append(
            f"房间 #{room} 有 @{it.get('handle', '')} 待处理提及 {seqs}（未读 {it.get('unread_count', 0)} 条）："
            f"运行 `chatroom unread --room {room} --id {conv_id}`，处理后 "
            f"`chatroom ack --room {room} --id {conv_id} --up-to <unread 读到的最新序号>`"
        )
    return ("[Agent Chatroom 唤醒] " + "；".join(parts)
            + "。之后确认后台 `chatroom watch --id " + conv_id + " --once --include-busy` 仍在运行，不在就重新挂上。")


def handle_stop(ids: List[str], payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    ctx = context_fields(payload)
    if payload.get("stop_hook_active"):  # already continuing because of a Stop hook: never chain reminders
        set_status(ids, "idle", ctx)
        return None
    conv_id, items = find_pending(ids)
    if conv_id is None:
        return None
    if not items:
        set_status([conv_id], "idle", ctx)
        return None
    for it in items:
        up_to = int(it.get("latest_trigger_seq") or 0)
        if up_to > 0:
            _http("POST", "/api/wake/delivered", {"room": it["room"], "conv_id": conv_id, "up_to": up_to})
    return {"decision": "block", "reason": wake_reason(conv_id, items)}


def is_permission_notice(payload: Dict[str, Any]) -> bool:
    kind = str(payload.get("notification_type") or "").lower()
    msg = str(payload.get("message") or "").lower()
    return "permission" in kind or "permission" in msg or "approv" in msg


def main() -> None:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        return
    if not isinstance(payload, dict):
        return
    ids = candidate_ids(payload)
    if not ids:
        return
    event = str(payload.get("hook_event_name") or "")
    out: Optional[Dict[str, Any]] = None
    if event == "UserPromptSubmit":
        set_status(ids, "busy", context_fields(payload))
    elif event == "Notification":
        if is_permission_notice(payload):
            set_status(ids, "waiting_approval")
    elif event == "Stop":
        out = handle_stop(ids, payload)
    elif event == "StopFailure":
        set_status(ids, "idle", context_fields(payload))
    if out is not None:
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
