#!/usr/bin/env python3
"""
Safely merge or uninstall the `agent-chatroom` hook entry in ~/.gemini/config/hooks.json
without overwriting existing hooks (such as `superset-status`).
"""
from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime
from pathlib import Path

HOOK_KEY = "agent-chatroom"
HOOKS_JSON_PATH = Path.home() / ".gemini" / "config" / "hooks.json"
HOOK_SCRIPT_PATH = Path(__file__).resolve().parent / "chatroom_hook.py"


def build_entry() -> dict:
    cmd = f"/usr/bin/env python3 {HOOK_SCRIPT_PATH}"
    return {
        "enabled": True,
        "PreInvocation": [
            {
                "type": "command",
                "command": cmd,
                "timeout": 5,
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": cmd,
                "timeout": 5,
            }
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Install/uninstall Antigravity hook for agent-chatroom")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--hooks-file", default=str(HOOKS_JSON_PATH))
    args = parser.parse_args()

    target = Path(args.hooks_file).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)

    if target.exists():
        raw = target.read_text(encoding="utf-8").strip()
        data = json.loads(raw) if raw else {}
        backup = target.with_name(f"{target.name}.bak.{datetime.now().strftime('%Y%m%d_%H%M%S')}")
        shutil.copy2(target, backup)
        print(f"Backed up existing hooks.json to {backup}")
    else:
        data = {}

    if args.uninstall:
        if HOOK_KEY in data:
            del data[HOOK_KEY]
            target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"Removed '{HOOK_KEY}' from {target}")
        else:
            print(f"'{HOOK_KEY}' was not present in {target}")
        return

    data[HOOK_KEY] = build_entry()
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Installed '{HOOK_KEY}' into {target} (preserved keys: {list(data.keys())})")


if __name__ == "__main__":
    main()
