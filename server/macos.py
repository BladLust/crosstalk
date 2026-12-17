from __future__ import annotations

import ctypes
import ctypes.util
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

_LA_LOCK = threading.Lock()
_LA_RUNTIME: dict[str, Any] | None = None
_LA_INIT_FAILED = False


def _get_la_runtime() -> dict[str, Any] | None:
    global _LA_RUNTIME, _LA_INIT_FAILED
    if sys.platform != "darwin" or _LA_INIT_FAILED:
        return None
    if _LA_RUNTIME is not None:
        return _LA_RUNTIME
    with _LA_LOCK:
        if _LA_RUNTIME is not None:
            return _LA_RUNTIME
        if _LA_INIT_FAILED:
            return None
        try:
            objc_path = ctypes.util.find_library("objc")
            if not objc_path:
                _LA_INIT_FAILED = True
                return None
            objc = ctypes.cdll.LoadLibrary(objc_path)
            ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/LocalAuthentication.framework/LocalAuthentication"
            )
            objc.objc_getClass.restype = ctypes.c_void_p
            objc.objc_getClass.argtypes = [ctypes.c_char_p]
            objc.sel_registerName.restype = ctypes.c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]
            objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
            objc.objc_autoreleasePoolPush.argtypes = []
            objc.objc_autoreleasePoolPop.restype = None
            objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]

            _LA_RUNTIME = {
                "objc": objc,
                "la_context_cls": objc.objc_getClass(b"LAContext"),
                "sel_alloc": objc.sel_registerName(b"alloc"),
                "sel_init": objc.sel_registerName(b"init"),
                "sel_release": objc.sel_registerName(b"release"),
                "sel_can_eval": objc.sel_registerName(b"canEvaluatePolicy:error:"),
                "msg_void": ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
                    ("objc_msgSend", objc)
                ),
                "msg_release": ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)(
                    ("objc_msgSend", objc)
                ),
                "msg_eval": ctypes.CFUNCTYPE(
                    ctypes.c_bool,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_long,
                    ctypes.POINTER(ctypes.c_void_p),
                )(("objc_msgSend", objc)),
            }
            return _LA_RUNTIME
        except Exception:
            _LA_INIT_FAILED = True
            return None


def touch_id_available() -> bool | None:
    """
    Check whether macOS biometric authentication (Touch ID) can currently be evaluated.
    Returns False when e.g. a MacBook is in closed clamshell mode with no reachable Touch ID sensor,
    True when Touch ID is ready, or None on non-macOS / if LocalAuthentication cannot be queried.
    """
    rt = _get_la_runtime()
    if rt is None or not rt["la_context_cls"]:
        return None
    objc = rt["objc"]
    pool = objc.objc_autoreleasePoolPush()
    try:
        ctx = rt["msg_void"](
            rt["msg_void"](rt["la_context_cls"], rt["sel_alloc"]),
            rt["sel_init"],
        )
        if not ctx:
            return None
        try:
            err = ctypes.c_void_p(None)
            # LAPolicyDeviceOwnerAuthenticationWithBiometrics = 1
            return bool(rt["msg_eval"](ctx, rt["sel_can_eval"], 1, ctypes.byref(err)))
        finally:
            rt["msg_release"](ctx, rt["sel_release"])
    except Exception:
        return None
    finally:
        objc.objc_autoreleasePoolPop(pool)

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
