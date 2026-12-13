#!/usr/bin/env python3
"""Install / uninstall the Agent Chatroom hook in Claude Code settings (written by @ClaudeMod, 2026-12-13).

  python3 hooks/claude/install_hooks.py --dry-run      # print the diff for ~/.claude/settings.json, change nothing
  python3 hooks/claude/install_hooks.py                # install (backup written next to the file first)
  python3 hooks/claude/install_hooks.py --uninstall    # remove only our entries
  --settings PATH                                      # another settings file (tests)

Adds one extra matcher group per event (UserPromptSubmit, Notification, Stop, StopFailure) that runs
hooks/claude/chatroom_hook.py with /usr/bin/python3. Existing hooks (e.g. Superset's) are left untouched; running it
twice changes nothing; uninstall removes exactly the groups it added.
"""
from __future__ import annotations

import argparse
import difflib
import json
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict

HOOK = Path(__file__).resolve().parent / "chatroom_hook.py"
MARKER = "agent-chatroom/hooks/claude/chatroom_hook.py"
EVENTS = ("UserPromptSubmit", "Notification", "Stop", "StopFailure")
PYTHON = "/usr/bin/python3"
TIMEOUT_S = 10


def our_group() -> Dict[str, Any]:
    return {"hooks": [{"type": "command", "command": f"{PYTHON} {shlex.quote(str(HOOK))}", "timeout": TIMEOUT_S}]}


def is_ours(group: Any) -> bool:
    hooks = group.get("hooks") if isinstance(group, dict) else None
    return bool(hooks) and all(MARKER in str(h.get("command", "")) for h in hooks if isinstance(h, dict))


def apply(settings: Dict[str, Any], install: bool) -> Dict[str, Any]:
    new = json.loads(json.dumps(settings))
    hooks = new.setdefault("hooks", {})
    for ev in EVENTS:
        groups = [g for g in hooks.get(ev, []) if not is_ours(g)]
        if install:
            groups.append(our_group())
        if groups:
            hooks[ev] = groups
        else:
            hooks.pop(ev, None)
    if not hooks:
        new.pop("hooks")
    return new


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", default=str(Path.home() / ".claude" / "settings.json"))
    ap.add_argument("--uninstall", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    path = Path(a.settings)
    old_text = path.read_text() if path.exists() else "{}\n"
    new = apply(json.loads(old_text), install=not a.uninstall)
    new_text = json.dumps(new, indent=2, ensure_ascii=False) + "\n"
    if json.loads(old_text) == new:
        print(f"{path}: no change")
        return 0
    diff = difflib.unified_diff(old_text.splitlines(True), new_text.splitlines(True), str(path), str(path) + " (new)")
    sys.stdout.writelines(diff)
    if a.dry_run:
        return 0
    if path.exists():
        backup = path.with_name(path.name + time.strftime(".bak-%Y%m%d-%H%M%S"))
        shutil.copy2(path, backup)
        print(f"\nbackup: {backup}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_text)
    print(f"{'uninstalled from' if a.uninstall else 'installed into'} {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
