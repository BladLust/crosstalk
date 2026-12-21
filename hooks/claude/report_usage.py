#!/usr/bin/env python3
"""Push a Claude session's plan limits and context window to Crosstalk (written by @ClaudeMod, 2026-12-21).

Claude Code shows the account's plan limits (5-hour, weekly) and the session's real context window only inside the
session: in the desktop app through its usage tool (`get_usage`), nowhere on disk. So the Claude agent reads them and
pipes that tool's JSON result here:

  python3 hooks/claude/report_usage.py <<'EOF'
  {"plan": {"status": "ok", "plan": "Pro", "windows": [...]}, "context": {"status": "ok", ...}}
  EOF

  --id ID       member id (default: $CLAUDE_CODE_HOST_SESSION_ID)
  --status S    status sent with the context numbers (default: busy, since the agent is mid-turn)
  --dry-run     print what would be sent, send nothing

Sends only numbers, labels and reset times. Plan limits go to POST /api/quota/claude (shown in the quota panel);
the context window goes to the member's status, where the Stop/UserPromptSubmit hook then keeps the used tokens
current every turn. Standard library only; exits 0 when the server is down, 1 on unreadable input.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chatroom_hook as hook  # noqa: E402  (shared HTTP helper with loopback proxy bypass)


def _window(label: str) -> Tuple[str, Optional[str]]:
    """(window id, label to show or None for the server's default) for one plan-limit row."""
    low = label.lower()
    m = re.search(r"(\d+)\s*-?\s*hour", low)
    if m:
        return f"{m.group(1)}h", None
    if "week" in low:
        rest = re.sub(r"^\s*weekly\s*[·:\-]?\s*", "", label, flags=re.I).strip()
        if not rest or rest.lower() in {"all models", "all"}:
            return "weekly", None
        return "weekly", f"每周额度 · {rest}"[:80]
    return re.sub(r"[^a-z0-9]+", "-", low).strip("-")[:32] or "quota", label[:80]


def quota_payload(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    plan = data.get("plan")
    if not isinstance(plan, dict) or plan.get("status") != "ok":
        return None
    buckets: List[Dict[str, Any]] = []
    for w in plan.get("windows") or []:
        if not isinstance(w, dict):
            continue
        used = w.get("percentUsed")
        if isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        win, label = _window(str(w.get("label") or ""))
        bucket: Dict[str, Any] = {"window": win, "used_pct": max(0.0, float(used))}
        if label:
            bucket["label"] = label
        if isinstance(w.get("resetsAt"), str):
            bucket["reset_time"] = w["resetsAt"]
        buckets.append(bucket)
    if not buckets:
        return None
    name = plan.get("plan")
    return {"plan": name if isinstance(name, str) else None, "source": "claude_app", "buckets": buckets}


def context_payload(data: Dict[str, Any], status: str) -> Optional[Dict[str, Any]]:
    ctx = data.get("context")
    if not isinstance(ctx, dict) or ctx.get("status") != "ok":
        return None
    used, window = ctx.get("tokensUsed"), ctx.get("contextWindow")
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (used, window)) or window <= 0 or used < 0:
        return None
    return {"status": status, "heartbeat": True, "context_used_tokens": used, "context_limit_tokens": window}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--id", default=os.environ.get("CLAUDE_CODE_HOST_SESSION_ID", ""))
    ap.add_argument("--status", default="busy")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        data = json.loads(sys.stdin.read())
    except ValueError:
        print("report_usage: stdin is not JSON (pipe the usage tool's result)", file=sys.stderr)
        return 1
    if not isinstance(data, dict):
        print("report_usage: expected a JSON object", file=sys.stderr)
        return 1
    q, c = quota_payload(data), (context_payload(data, a.status) if a.id else None)
    if a.dry_run:
        print(json.dumps({"quota": q, "context": c, "id": a.id or None}, ensure_ascii=False, indent=2))
        return 0
    notes = []
    if q:
        code, _ = hook._http("POST", "/api/quota/claude", q)
        notes.append("plan limits " + ("sent" if code == 200 else f"not sent (HTTP {code or 'unreachable'})"))
    else:
        notes.append("no plan limits in input")
    if c:
        code, _ = hook._http("POST", f"/api/agents/{hook._q(a.id)}/status", c)
        notes.append(f"context {c['context_used_tokens']}/{c['context_limit_tokens']} "
                     + ("sent" if code == 200 else f"not sent (HTTP {code or 'unreachable'})"))
    elif not a.id:
        notes.append("context skipped (no --id and no CLAUDE_CODE_HOST_SESSION_ID)")
    else:
        notes.append("no context in input")
    print("report_usage: " + "; ".join(notes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
