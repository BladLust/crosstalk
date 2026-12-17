from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

from . import config


def notify_human(room: str, sender: str, preview: str) -> None:
    """Fire a non-blocking macOS system notification when the human user is mentioned."""
    if sys.platform != "darwin":
        return
    clean_preview = (preview or "").replace("\n", " ").strip()
    if len(clean_preview) > 140:
        clean_preview = clean_preview[:137] + "..."
    script = (
        "on run argv\n"
        "  set msgText to item 1 of argv\n"
        "  set titleText to item 2 of argv\n"
        "  set subText to item 3 of argv\n"
        '  display notification msgText with title titleText subtitle subText sound name "Glass"\n'
        "end run\n"
    )
    try:
        subprocess.Popen(
            [
                "osascript",
                "-e",
                script,
                clean_preview or f"@{sender} mentioned you",
                f"Agent Chatroom · #{room}",
                f"来自 @{sender} 的 @{config.HUMAN_HANDLE} 提醒",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def open_with_dialog(file_path: str) -> None:
    """
    Open macOS native 'Choose Application' dialog and open file_path with selected app.
    Wrapped in `tell application "Finder"` + `activate` to avoid macOS error -1713
    ('No user interaction allowed') when invoked from a background server process.
    """
    if sys.platform != "darwin":
        return
    resolved = str(Path(file_path).expanduser().resolve())
    script = (
        "on run argv\n"
        "  set targetPath to item 1 of argv\n"
        "  set fileName to item 2 of argv\n"
        "  try\n"
        '    tell application "Finder"\n'
        "      activate\n"
        '      set chosenApp to choose application with prompt ("选择打开 " & fileName & " 的应用：") as alias\n'
        "    end tell\n"
        "    set appPath to POSIX path of chosenApp\n"
        '    do shell script "open -a " & quoted form of appPath & " " & quoted form of targetPath\n'
        "  on error errMsg number errNum\n"
        "    if errNum is not -128 then\n"
        '      error errMsg number errNum\n'
        "    end if\n"
        "  end try\n"
        "end run\n"
    )

    def _run() -> None:
        try:
            proc = subprocess.run(
                ["osascript", "-e", script, resolved, Path(resolved).name],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0 and proc.stderr.strip():
                print(f"[macos.open_with_dialog] error: {proc.stderr.strip()}", file=sys.stderr, flush=True)
        except Exception as exc:
            print(f"[macos.open_with_dialog] exception: {exc}", file=sys.stderr, flush=True)

    threading.Thread(target=_run, daemon=True).start()


def reveal_in_finder(file_path: str) -> None:
    if sys.platform != "darwin":
        return
    resolved = str(Path(file_path).expanduser().resolve())
    try:
        subprocess.Popen(
            ["open", "-R", resolved],
            stdout=subprocess.DEVNULL,
            stderr=sys.stderr,
        )
    except Exception as exc:
        print(f"[macos.reveal_in_finder] exception: {exc}", file=sys.stderr, flush=True)
