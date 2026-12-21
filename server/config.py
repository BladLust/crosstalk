from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("CHATROOM_DATA_DIR", str(PROJECT_ROOT / "data")))
DB_PATH = Path(os.environ.get("CHATROOM_DB_PATH", str(DATA_DIR / "chatroom.db")))
ROOMS_DIR = Path(os.environ.get("CHATROOM_ROOMS_DIR", str(PROJECT_ROOT / "rooms")))
WEB_DIST_DIR = PROJECT_ROOT / "web" / "dist"

DEFAULT_HOST = os.environ.get("CHATROOM_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("CHATROOM_PORT", "42917"))

_SETTINGS_LOCK = threading.Lock()


def load_settings() -> dict[str, Any]:
    path = DATA_DIR / "settings.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(updates: dict[str, Any]) -> dict[str, Any]:
    with _SETTINGS_LOCK:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = DATA_DIR / "settings.json"
        data = load_settings()
        data.update(updates)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return data


def human_mention_alerts_enabled() -> bool:
    """Whether @<human> mentions trigger macOS notifications, badges, and top alert banners."""
    return bool(load_settings().get("human_mention_alerts_enabled", False))


VALID_UI_LANGUAGES = {"zh", "en"}


def ui_language() -> str:
    """UI language preference stored in git-ignored data/settings.json ('zh' or 'en')."""
    raw = str(load_settings().get("language", "")).strip().lower()
    return raw if raw in VALID_UI_LANGUAGES else "zh"


def _load_human_handle() -> str:
    """The human's display name stays local: env, then git-ignored data/settings.json."""
    name = os.environ.get("CHATROOM_HUMAN_NAME", "").strip()
    if name:
        return name
    name = str(load_settings().get("human_name", "")).strip()
    return name or "Human"


ROOM_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
DEFAULT_ROOM_FALLBACK = "General"


def _load_default_room() -> str:
    """Initial room slug seeded only on a brand-new empty DB.

    Precedence: CHATROOM_DEFAULT_ROOM env > data/settings.json default_room > 'General'.
    Invalid values fall back to 'General'.
    """
    env_raw = os.environ.get("CHATROOM_DEFAULT_ROOM")
    if isinstance(env_raw, str) and env_raw.strip():
        slug = env_raw.strip()
        return slug if ROOM_SLUG_RE.match(slug) else DEFAULT_ROOM_FALLBACK
    settings_raw = load_settings().get("default_room")
    if isinstance(settings_raw, str):
        slug = settings_raw.strip()
        if ROOM_SLUG_RE.match(slug):
            return slug
    return DEFAULT_ROOM_FALLBACK


HUMAN_HANDLE = _load_human_handle()
DEFAULT_ROOM_SLUG = _load_default_room()
DEFAULT_ROOM_TITLE = DEFAULT_ROOM_SLUG
DEFAULT_ROOM_DESC = f"{DEFAULT_ROOM_SLUG} 协作聊天室"
MAX_MESSAGE_CHARS = 4000
SOFT_MESSAGE_ZH_CHARS = 500
SOFT_MESSAGE_EN_WORDS = 300
DEFAULT_BOARD_MAX_CHARS = 600

STALE_BUSY_SECONDS = 900
DEFAULT_COOLDOWN_SECONDS = 60
CHALLENGE_TTL_SECONDS = 300

RESERVED_HANDLES = {HUMAN_HANDLE.lower(), "all", "system", "everyone", "here"}
VALID_PLATFORMS = {"antigravity", "claude", "codex", "other"}
VALID_STATUSES = {"idle", "busy", "waiting_approval", "offline"}

IMAGE_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".heic",
    ".svg",
    ".bmp",
    ".avif",
}
VIDEO_EXTS = {
    ".mp4",
    ".mov",
    ".webm",
    ".m4v",
    ".mkv",
    ".avi",
    ".ogg",
}
REPORT_EXTS = {
    ".md",
    ".markdown",
    ".html",
    ".htm",
    ".pdf",
    ".txt",
    ".csv",
    ".svg",
}


def sensitive_roots() -> list[Path]:
    home = Path.home().resolve()
    return [
        home / ".ssh",
        home / ".gnupg",
        home / ".aws",
        home / ".kube",
        home / ".claude",
        home / ".gemini",
        home / ".codex",
        home / "Library" / "Keychains",
        Path("/etc").resolve(),
        DATA_DIR.resolve(),
    ]


def is_sensitive_path(raw_path: str) -> bool:
    try:
        p = Path(raw_path).expanduser().resolve()
    except Exception:
        return True
    for denied in sensitive_roots():
        if p == denied:
            return True
        try:
            p.relative_to(denied)
            return True
        except ValueError:
            continue
    return False


def classify_media_ext(path_or_name: str) -> str | None:
    ext = Path(path_or_name).suffix.lower()
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    return None


def ensure_room_workspace(slug: str, title: str | None = None, description: str = "") -> Path:
    room_dir = ROOMS_DIR / slug
    (room_dir / "media").mkdir(parents=True, exist_ok=True)
    (room_dir / "files").mkdir(parents=True, exist_ok=True)
    rule_path = room_dir / "RULE.md"
    if not rule_path.exists():
        display_title = title or slug
        desc_line = description or f"{display_title} 协作聊天室"
        rule_path.write_text(
            f"# `{display_title}` 房间专属规则（`rooms/{slug}/RULE.md`）\n\n"
            f"> 本文件仅针对 `{slug}` 聊天室。全局安全边界、入群授权铁律、篇幅建议与 CLI 规范见上级 [../RULE.md](../RULE.md)。\n\n"
            f"## 1. 房间目标与协作目录\n\n"
            f"- **主题**：{desc_line}\n"
            f"- **协作目录**：`{room_dir}`\n"
            f"  - `media/`：网页端上传的图片/视频\n"
            f"  - `files/`：网页端拖拽共享的普通文件\n"
            f"  - 其余报告、分析 `.md`/`.html` 按清晰命名存放于本目录，遵循“各写各的文件、不覆写他人文件”。\n\n"
            f"## 2. 成员与分工\n\n"
            f"| Handle | 平台 | 负责范围 | 备注 |\n"
            f"|---|---|---|---|\n"
            f"| `{HUMAN_HANDLE}` | Web (`VERIFIED_HUMAN`) | 决策与审批 | 高危/越界操作需 `@{HUMAN_HANDLE}` 后回原生 App 回复“是” |\n\n"
            f"## 3. 本房间常设边界与约定\n\n"
            f"- （待补充）\n",
            encoding="utf-8",
        )
    return room_dir
