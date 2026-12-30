from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote

from . import config

FENCED_CODE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
MENTION_RE = re.compile(r"(?:^|[\s(\[{\"'（【，。：；！？])@([A-Za-z0-9_-]+)")

# Match file:// URLs or local Unix paths preceded by start or separator (not part of http(s):// URL)
_PATH_STOP = r"\s)\]>\"'”’`（）【】《》「」『』，。、：；！？"
FILE_URL_RE = re.compile(rf"file://([^{_PATH_STOP}]+)")
LOCAL_PATH_RE = re.compile(
    rf"(?:^|[\s(\[{{\"'`（【《「『，。、：；！？])((?:/Users/|/home/|/tmp/|/var/|/private/tmp/|/private/var/|/opt/|/Volumes/|~/)[^{_PATH_STOP}]+)"
)
TRAILING_PUNCT = ".,;:!?)'\"”’）】》>」』】。，、：；！？"


def strip_code_spans(text: str) -> str:
    without_fenced = FENCED_CODE_RE.sub(" ", text)
    return INLINE_CODE_RE.sub(" ", without_fenced)


def parse_mentions(
    text: str,
    room_members: Iterable[dict],
    sender_conv_id: str | None,
    sender_role: str,
) -> dict:
    """
    Strictly parse explicit @mentions outside code blocks.
    Returns:
      {
        "raw": ["Neon", "all"],
        "is_all": bool,
        "mentions_human": bool,
        "targets": [{"conv_id": ..., "handle": ...}, ...]
      }
    """
    cleaned = strip_code_spans(text or "")
    raw_matches: list[str] = []
    seen_raw: set[str] = set()
    for match in MENTION_RE.finditer(cleaned):
        token = match.group(1)
        lower = token.lower()
        if lower not in seen_raw:
            seen_raw.add(lower)
            raw_matches.append(token)

    members_list = list(room_members)
    member_by_lower = {m["handle"].lower(): m for m in members_list}

    is_all = any(t.lower() == "all" for t in raw_matches)
    mentions_human = (
        any(t.lower() == config.HUMAN_HANDLE.lower() for t in raw_matches)
        and sender_role != "human"
    )

    targets: list[dict] = []
    target_ids: set[str] = set()

    if is_all:
        for m in members_list:
            if m["conv_id"] == sender_conv_id:
                continue
            if not m.get("include_in_all", True):
                continue
            if m["conv_id"] not in target_ids:
                target_ids.add(m["conv_id"])
                targets.append({"conv_id": m["conv_id"], "handle": m["handle"]})

    # Always resolve explicit @handle mentions too (even alongside @all), so agents
    # excluded from @all still wake up whenever explicitly mentioned by name.
    for token in raw_matches:
        m = member_by_lower.get(token.lower())
        if m and m["conv_id"] != sender_conv_id and m["conv_id"] not in target_ids:
            target_ids.add(m["conv_id"])
            targets.append({"conv_id": m["conv_id"], "handle": m["handle"]})

    resolved_handles = [t["handle"] for t in targets]
    if mentions_human:
        resolved_handles.append(config.HUMAN_HANDLE)

    return {
        "raw": raw_matches,
        "resolved": resolved_handles,
        "is_all": is_all,
        "mentions_human": mentions_human,
        "targets": targets,
    }


def _normalize_file_path(raw: str) -> str:
    cleaned = raw.strip().rstrip(TRAILING_PUNCT)
    if cleaned.startswith("file://"):
        cleaned = unquote(cleaned[len("file://") :])
    # Strip line anchor like #L10-L20 if present
    if "#" in cleaned:
        base, frag = cleaned.split("#", 1)
        if frag.startswith("L") or frag.startswith("line"):
            cleaned = base
    if cleaned.startswith("~/"):
        cleaned = os.path.expanduser(cleaned)
    return cleaned


def extract_file_paths(text: str, explicit_files: Iterable[str] | None = None) -> list[str]:
    """
    Extract unique normalized local file paths from explicit files and text
    (outside fenced code blocks) without touching the filesystem.
    """
    candidates: list[str] = []
    seen: set[str] = set()

    def add_candidate(raw: str) -> None:
        norm = _normalize_file_path(raw)
        if not norm or norm in seen:
            return
        seen.add(norm)
        candidates.append(norm)

    for f in explicit_files or []:
        add_candidate(f)

    raw_text = text or ""
    if raw_text and "/" in raw_text:
        cleaned = FENCED_CODE_RE.sub(" ", raw_text) if "```" in raw_text else raw_text
        if "file://" in cleaned:
            for m in FILE_URL_RE.finditer(cleaned):
                add_candidate("file://" + m.group(1))
        for m in LOCAL_PATH_RE.finditer(cleaned):
            add_candidate(m.group(1))
    return candidates


def extract_file_refs(text: str, explicit_files: Iterable[str] | None = None) -> list[dict]:
    """
    Combine explicit file paths and local paths found in text (outside fenced code blocks).
    """
    refs: list[dict] = []
    for path_str in extract_file_paths(text, explicit_files):
        p = Path(path_str)
        exists = p.exists()
        is_dir = p.is_dir() if exists else False
        size = p.stat().st_size if (exists and not is_dir) else None
        refs.append(
            {
                "path": path_str,
                "name": p.name or path_str,
                "exists": exists,
                "is_dir": is_dir,
                "size": size,
                "ext": p.suffix.lower(),
            }
        )
    return refs
