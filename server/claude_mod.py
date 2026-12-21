"""Status and one-click install of the crosstalk-quota Claude Code mod (hooks/claude/mod).

The mod sends the account's plan windows to /api/quota/claude after every Claude Code turn, with no
model call, and gives chatroom_hook.py the session's real context window. Installing it is what lets
the quota bar fill itself.

Both entry points run the `claude` CLI with fixed arguments: nothing from a request reaches a command.
"""

from __future__ import annotations

import glob
import json
import os
import shlex
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

from . import config

PLUGIN = "crosstalk-quota"
MARKETPLACE = "crosstalk"
PLUGIN_ID = f"{PLUGIN}@{MARKETPLACE}"
MOD_DIR = config.PROJECT_ROOT / "hooks" / "claude" / "mod"

_LIST_TIMEOUT_S = 20
_INSTALL_TIMEOUT_S = 120
_install_lock = threading.Lock()


def _version_key(path: str) -> tuple[int, ...]:
    # .../claude-code/<2.1.353>/<build>/claude.app/...
    parts = Path(path).parts
    try:
        ver = parts[parts.index("claude-code") + 1]
        return tuple(int(p) for p in ver.split("."))
    except (ValueError, IndexError):
        return ()


def find_claude() -> str | None:
    """The `claude` CLI: CHATROOM_CLAUDE_BIN, then PATH, then the usual install spots, then the
    engine the desktop app keeps for itself (for people who only installed the app)."""
    override = os.environ.get("CHATROOM_CLAUDE_BIN", "").strip()
    if override:
        return override if os.access(override, os.X_OK) else None
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    for cand in (home / ".local" / "bin" / "claude", home / ".claude" / "local" / "claude"):
        if os.access(cand, os.X_OK):
            return str(cand)
    pattern = str(home / "Library" / "Application Support" / "Claude" / "claude-code" / "*" / "*"
                  / "claude.app" / "Contents" / "MacOS" / "claude")
    bundled = [p for p in glob.glob(pattern) if os.access(p, os.X_OK)]
    return max(bundled, key=_version_key) if bundled else None


def install_command() -> str:
    """What to run by hand (or ask a Claude agent to run) where the button cannot."""
    return f"claude plugin install {PLUGIN} --marketplace {shlex.quote(str(MOD_DIR))} --scope user"


def _run(cli: str, args: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [cli, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )


def _tail(proc: subprocess.CompletedProcess[str]) -> str:
    text = (proc.stderr or "").strip() or (proc.stdout or "").strip()
    return text.splitlines()[-1][:300] if text else f"exit {proc.returncode}"


def status() -> dict[str, Any]:
    out: dict[str, Any] = {
        "plugin": PLUGIN_ID,
        "installed": False,
        "enabled": False,
        "cli": None,
        "error": None,
        "install_command": install_command(),
    }
    if not (MOD_DIR / ".claude-plugin" / "plugin.json").is_file():
        out["error"] = "仓库里缺少 hooks/claude/mod"
        return out
    cli = find_claude()
    out["cli"] = cli
    if not cli:
        out["error"] = "找不到 claude CLI"
        return out
    try:
        proc = _run(cli, ["plugin", "list", "--json"], _LIST_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as exc:
        out["error"] = f"claude plugin list 失败：{type(exc).__name__}"
        return out
    if proc.returncode != 0:
        out["error"] = f"claude plugin list 失败：{_tail(proc)}"
        return out
    try:
        items = json.loads(proc.stdout or "[]")
    except ValueError:
        out["error"] = "claude plugin list 输出无法解析"
        return out
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and item.get("id") == PLUGIN_ID:
            out["installed"] = True
            out["enabled"] = bool(item.get("enabled"))
            break
    return out


def install() -> dict[str, Any]:
    """Install the mod for the user (every Claude Code session started afterwards), or re-enable it."""
    with _install_lock:
        before = status()
        if before["error"] or (before["installed"] and before["enabled"]):
            return before
        cli = before["cli"]
        if before["installed"]:
            args = ["plugin", "enable", PLUGIN_ID, "--scope", "user"]
        else:
            args = ["plugin", "install", PLUGIN, "--marketplace", str(MOD_DIR), "--scope", "user", "--json"]
        try:
            proc = _run(cli, args, _INSTALL_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired) as exc:
            after = status()
            after["error"] = after["error"] or f"安装失败：{type(exc).__name__}"
            return after
        after = status()
        if proc.returncode != 0 and not (after["installed"] and after["enabled"]):
            after["error"] = after["error"] or f"安装失败：{_tail(proc)}"
        return after
