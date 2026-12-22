"""Local platform quota and per-session context usage collectors.

Reads strictly structured numeric metadata only (never prompt text, credentials,
or raw file paths):
  - Antigravity: `agy usage --json` (configurable via CHATROOM_AGY_BIN)
  - Codex: local `token_count` events under `~/.codex/sessions` (configurable
    via CHATROOM_CODEX_SESSIONS_DIR / CODEX_HOME)
  - Claude: plan limits pushed by the Claude side (POST /api/quota/claude, see
    hooks/claude/report_usage.py) and kept in DATA_DIR/claude-quota.json, since
    Claude Code exposes them to the session but not to a local file or CLI

Every probe degrades gracefully when a CLI or local session directory is absent.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config, db

DEFAULT_QUOTA_TTL_SECONDS = 60.0
DEFAULT_AGY_TIMEOUT_SECONDS = 20.0
_QUOTA_TRANSIENT_ERROR_TTL_SECONDS = 10.0
_CODEX_QUOTA_FILE_LIMIT = 12
_CODEX_TAIL_INITIAL_BYTES = 512 * 1024
_CODEX_TAIL_MAX_BYTES = 2 * 1024 * 1024
_CODEX_MISSING_RECHECK_SECONDS = 15.0

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")

_quota_lock = threading.Lock()
_quota_cache: dict[str, Any] | None = None
_quota_cache_monotonic: float = 0.0
_quota_cache_ttl: float = DEFAULT_QUOTA_TTL_SECONDS

_codex_session_lock = threading.Lock()
# (resolved_root_str, conv_id_lower) -> (path | None, mtime_ns, size, parsed_context | None, checked_monotonic)
_codex_session_cache: dict[tuple[str, str], tuple[Path | None, int, int, dict[str, Any] | None, float]] = {}

_agy_session_lock = threading.Lock()
# (resolved_root_str, conv_id_lower) -> (path | None, mtime_ns, size, parsed_context | None, checked_monotonic)
_agy_session_cache: dict[tuple[str, str], tuple[Path | None, int, int, dict[str, Any] | None, float]] = {}

_AGY_GEMINI_CONTEXT_LIMIT = 524_288  # Antigravity effective 512K context window before auto-compaction
_AGY_512K_MODEL_PREFIXES = (
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-hydrogen",
    "gemini-helium",
    "gemini-pro-orchestrator",
)


def clear_caches() -> None:
    """Reset in-memory quota and session lookup caches (useful in tests)."""
    global _quota_cache, _quota_cache_monotonic, _quota_cache_ttl
    with _quota_lock:
        _quota_cache = None
        _quota_cache_monotonic = 0.0
        _quota_cache_ttl = DEFAULT_QUOTA_TTL_SECONDS
    with _codex_session_lock:
        _codex_session_cache.clear()
    with _agy_session_lock:
        _agy_session_cache.clear()


def is_quota_enabled() -> bool:
    raw = os.environ.get("CHATROOM_QUOTA_ENABLED", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def quota_ttl_seconds() -> float:
    raw = os.environ.get("CHATROOM_QUOTA_TTL_SECONDS", "").strip()
    if raw:
        try:
            val = float(raw)
            if math.isfinite(val) and val >= 0:
                return val
        except ValueError:
            pass
    return DEFAULT_QUOTA_TTL_SECONDS


def agy_timeout_seconds() -> float:
    raw = os.environ.get("CHATROOM_AGY_TIMEOUT_SECONDS", "").strip()
    if raw:
        try:
            val = float(raw)
            if math.isfinite(val) and val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_AGY_TIMEOUT_SECONDS


def codex_sessions_dir() -> Path | None:
    if not is_quota_enabled():
        return None
    if "CHATROOM_CODEX_SESSIONS_DIR" in os.environ:
        raw = os.environ["CHATROOM_CODEX_SESSIONS_DIR"].strip()
        return Path(raw).expanduser() if raw else None
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    base = Path(codex_home).expanduser() if codex_home else (Path.home() / ".codex")
    return base / "sessions"


def agy_brain_dir() -> Path | None:
    if not is_quota_enabled():
        return None
    if "CHATROOM_AGY_BRAIN_DIR" in os.environ:
        raw = os.environ["CHATROOM_AGY_BRAIN_DIR"].strip()
        return Path(raw).expanduser() if raw else None
    return Path.home() / ".gemini" / "antigravity" / "brain"


def _agy_context_limit_for_model(model: str | None) -> int | None:
    raw_override = os.environ.get("CHATROOM_AGY_CONTEXT_LIMIT", "").strip()
    if raw_override:
        try:
            val = int(raw_override)
            if val > 0:
                return val
        except ValueError:
            pass
    m = (model or "").strip().lower()
    if not m:
        return None
    if any(m.startswith(prefix) for prefix in _AGY_512K_MODEL_PREFIXES):
        return _AGY_GEMINI_CONTEXT_LIMIT
    return None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _clamp_pct(val: float) -> float:
    return round(max(0.0, min(100.0, val)), 1)


def _finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _positive_int(val: Any) -> int | None:
    f = _finite_float(val)
    if f is None or f < 1.0:
        return None
    return int(f)


def _non_negative_int(val: Any) -> int | None:
    f = _finite_float(val)
    if f is None or f < 0.0:
        return None
    return int(f)


def _window_meta(window: str | None, window_minutes: int | None = None) -> tuple[str, str, int]:
    """Return (normalized_window, human_label, sort_rank)."""
    w = (window or "").strip().lower()
    if w in {"5h", "five_hour", "5hr"} or (window_minutes is not None and 240 <= window_minutes <= 360):
        return "5h", "5 小时额度", 1
    if w in {"weekly", "7d", "week"} or (window_minutes is not None and 9000 <= window_minutes <= 11520):
        return "weekly", "每周额度", 2
    if window_minutes is not None and window_minutes > 0:
        if window_minutes % 1440 == 0:
            days = window_minutes // 1440
            return f"{days}d", f"{days} 天额度", 3
        if window_minutes % 60 == 0:
            hours = window_minutes // 60
            return f"{hours}h", f"{hours} 小时额度", 3
        return f"{window_minutes}m", f"{window_minutes} 分钟额度", 3
    if w:
        return w, w, 4
    return "quota", "额度", 5


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    return s or "default"


def _epoch_to_iso(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    try:
        dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
        return dt.isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OSError, OverflowError, ValueError):
        return None


def _normalize_iso(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    dt = db.parse_iso(value.strip())
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_agy_usage_json(raw_text: str, now_iso: str | None = None) -> dict[str, Any]:
    """Parse stdout from `agy usage --json` into a normalized provider payload."""
    ts = now_iso or db.utc_now_iso()
    base = {
        "platform": "antigravity",
        "label": "Antigravity",
        "available": False,
        "source": "agy_cli",
        "updated_at": ts,
        "error": None,
        "groups": [],
    }
    try:
        payload = json.loads(raw_text)
    except ValueError:
        base["error"] = "无法解析 agy usage 输出"
        return base

    if not isinstance(payload, dict):
        base["error"] = "agy usage 输出格式无效"
        return base

    status = str(payload.get("status") or "").upper()
    if status and status != "SUCCESS":
        base["error"] = f"agy usage 返回状态: {status}"
        return base

    cmd = payload.get("command")
    data = cmd.get("data") if isinstance(cmd, dict) else None
    raw_groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(raw_groups, list):
        base["error"] = "agy usage 未返回额度分组"
        return base

    groups: list[dict[str, Any]] = []
    for g in raw_groups:
        if not isinstance(g, dict):
            continue
        g_name = str(g.get("name") or "").strip() or "Models"
        raw_buckets = g.get("buckets")
        if not isinstance(raw_buckets, list):
            continue
        ranked_buckets: list[tuple[int, dict[str, Any]]] = []
        for b in raw_buckets:
            if not isinstance(b, dict):
                continue
            frac = _finite_float(b.get("remaining_fraction"))
            if frac is None:
                continue
            win, label, rank = _window_meta(str(b.get("window") or ""))
            bid = str(b.get("id") or f"{_slugify(g_name)}-{win}").strip()
            ranked_buckets.append(
                (
                    rank,
                    {
                        "id": bid,
                        "window": win,
                        "label": label,
                        "remaining_pct": _clamp_pct(float(frac) * 100.0),
                        "reset_time": _normalize_iso(b.get("reset_time")),
                    },
                )
            )
        ranked_buckets.sort(key=lambda pair: (pair[0], pair[1]["id"]))
        if ranked_buckets:
            groups.append(
                {
                    "id": _slugify(g_name),
                    "name": g_name,
                    "buckets": [b for _, b in ranked_buckets],
                }
            )

    if not groups:
        base["error"] = "未检测到可用额度数据"
        return base

    base["available"] = True
    base["groups"] = groups
    return base


def _parse_codex_rate_limit(rl: dict[str, Any], event_ts: str) -> dict[str, Any] | None:
    limit_id = str(rl.get("limit_id") or "codex").strip() or "codex"
    limit_name = str(rl.get("limit_name") or "").strip()
    if not limit_name:
        limit_name = "Codex" if limit_id.lower() == "codex" else limit_id

    ranked_buckets: list[tuple[int, dict[str, Any]]] = []
    for slot in ("primary", "secondary"):
        entry = rl.get(slot)
        if not isinstance(entry, dict):
            continue
        used_pct = _finite_float(entry.get("used_percent"))
        if used_pct is None:
            continue
        win_mins_raw = entry.get("window_minutes")
        win_mins: int | None = None
        if win_mins_raw is not None:
            win_mins = _positive_int(win_mins_raw)
            if win_mins is None:
                continue
        win, label, rank = _window_meta(None, win_mins)
        ranked_buckets.append(
            (
                rank,
                {
                    "id": f"{_slugify(limit_id)}-{win}-{slot}",
                    "window": win,
                    "label": label,
                    "remaining_pct": _clamp_pct(100.0 - used_pct),
                    "reset_time": _epoch_to_iso(entry.get("resets_at")),
                },
            )
        )

    if not ranked_buckets:
        return None
    ranked_buckets.sort(key=lambda pair: (pair[0], pair[1]["id"]))
    plan_type = rl.get("plan_type")
    return {
        "limit_id": limit_id,
        "name": limit_name,
        "plan_type": str(plan_type).strip() if isinstance(plan_type, str) and plan_type.strip() else None,
        "updated_at": event_ts,
        "buckets": [b for _, b in ranked_buckets],
    }


def _parse_codex_context_info(info: dict[str, Any], event_ts: str, model: str | None = None) -> dict[str, Any] | None:
    limit_tokens = _positive_int(info.get("model_context_window"))
    if limit_tokens is None:
        return None

    last_usage = info.get("last_token_usage")
    if not isinstance(last_usage, dict):
        return None

    used_tokens = _non_negative_int(last_usage.get("total_tokens"))
    if used_tokens is None:
        inp = _non_negative_int(last_usage.get("input_tokens"))
        if inp is None:
            return None
        out_raw = last_usage.get("output_tokens")
        if out_raw is None:
            out = 0
        else:
            out = _non_negative_int(out_raw)
            if out is None:
                return None
        used_tokens = inp + out

    remaining_tokens = max(0, limit_tokens - used_tokens)
    remaining_pct = _clamp_pct((remaining_tokens / limit_tokens) * 100.0)
    return {
        "used_tokens": used_tokens,
        "limit_tokens": limit_tokens,
        "remaining_tokens": remaining_tokens,
        "remaining_pct": remaining_pct,
        "model": model,
        "updated_at": event_ts,
        "source": "codex_session",
    }


def parse_codex_tail_lines(
    lines: list[bytes],
    fallback_updated_at: str,
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    """Parse JSONL tail lines (oldest->newest) and return (latest_context_usage, rate_limits_by_id)."""
    latest_context: dict[str, Any] | None = None
    latest_model: str | None = None
    rate_limits_by_id: dict[str, dict[str, Any]] = {}

    for raw_line in reversed(lines):
        if b'"token_count"' not in raw_line and b'"turn_context"' not in raw_line:
            continue
        try:
            obj = json.loads(raw_line.decode("utf-8", errors="ignore"))
            if not isinstance(obj, dict):
                continue

            obj_type = obj.get("type")
            payload = obj.get("payload")
            if not isinstance(payload, dict):
                continue

            if obj_type == "turn_context" and latest_model is None:
                m = payload.get("model")
                if isinstance(m, str) and m.strip():
                    latest_model = m.strip()[:80]
                continue

            if payload.get("type") != "token_count":
                continue

            event_ts = _normalize_iso(obj.get("timestamp")) or fallback_updated_at

            if latest_context is None:
                info = payload.get("info")
                if isinstance(info, dict):
                    ctx = _parse_codex_context_info(info, event_ts, model=latest_model)
                    if ctx is not None:
                        latest_context = ctx

            rl = payload.get("rate_limits")
            if isinstance(rl, dict):
                parsed_rl = _parse_codex_rate_limit(rl, event_ts)
                if parsed_rl is not None:
                    lid = parsed_rl["limit_id"]
                    if lid not in rate_limits_by_id:
                        rate_limits_by_id[lid] = parsed_rl
        except Exception:
            continue

    if latest_context is not None and latest_context.get("model") is None and latest_model is not None:
        latest_context["model"] = latest_model

    return latest_context, rate_limits_by_id


def _read_tail_lines(path: Path, max_bytes: int) -> list[bytes]:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size <= 0:
                return []
            start = max(0, size - max_bytes)
            fh.seek(start)
            chunk = fh.read()
    except OSError:
        return []
    if start > 0:
        nl = chunk.find(b"\n")
        if nl == -1:
            return []
        chunk = chunk[nl + 1 :]
    return chunk.splitlines()


def _parse_codex_file_tail(
    path: Path,
    mtime_sec: float,
    *,
    need_ctx: bool = True,
    need_rls: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    fallback_iso = _epoch_to_iso(mtime_sec) or db.utc_now_iso()
    lines = _read_tail_lines(path, _CODEX_TAIL_INITIAL_BYTES)
    ctx, rls = parse_codex_tail_lines(lines, fallback_iso)
    missing_needed = (need_ctx and ctx is None) or (need_rls and not rls)
    if missing_needed:
        try:
            size = path.stat().st_size
        except OSError:
            return ctx, rls
        if size > _CODEX_TAIL_INITIAL_BYTES:
            lines = _read_tail_lines(path, _CODEX_TAIL_MAX_BYTES)
            ctx, rls = parse_codex_tail_lines(lines, fallback_iso)
    return ctx, rls


def _iter_safe_codex_files(root: Path) -> list[tuple[float, Path]]:
    try:
        resolved_root = root.resolve()
    except OSError:
        return []
    if not resolved_root.is_dir():
        return []

    found: list[tuple[float, Path]] = []
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        # Visit newest YYYY/MM/DD directories first
        dirnames.sort(reverse=True)
        for fname in filenames:
            if not fname.endswith(".jsonl"):
                continue
            cand = Path(dirpath) / fname
            try:
                resolved = cand.resolve()
                if not _is_within(resolved, resolved_root):
                    continue
                st = resolved.stat()
            except OSError:
                continue
            found.append((st.st_mtime, resolved))
    found.sort(key=lambda item: item[0], reverse=True)
    return found


def _find_codex_session_file(root: Path, conv_id_lower: str) -> Path | None:
    try:
        resolved_root = root.resolve()
    except OSError:
        return None
    if not resolved_root.is_dir():
        return None

    suffix = f"{conv_id_lower}.jsonl"
    best: tuple[float, Path] | None = None
    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        dirnames.sort(reverse=True)
        for fname in filenames:
            if not fname.lower().endswith(suffix):
                continue
            cand = Path(dirpath) / fname
            try:
                resolved = cand.resolve()
                if not _is_within(resolved, resolved_root):
                    continue
                st = resolved.stat()
            except OSError:
                continue
            if best is None or st.st_mtime > best[0]:
                best = (st.st_mtime, resolved)
        if best is not None:
            return best[1]
    return None


def lookup_codex_session_context(conv_id: str) -> dict[str, Any] | None:
    """Return auto-detected context usage for a local Codex thread UUID, or None."""
    try:
        cid = conv_id.strip()
        if not _UUID_RE.fullmatch(cid):
            return None
        sessions_root = codex_sessions_dir()
        if sessions_root is None or not sessions_root.is_dir():
            return None

        key = (str(sessions_root.resolve()), cid.lower())
        now_mono = time.monotonic()

        with _codex_session_lock:
            cached = _codex_session_cache.get(key)

        if cached is not None:
            cached_path, cached_mtime_ns, cached_size, cached_ctx, checked_mono = cached
            if cached_path is None:
                if now_mono - checked_mono < _CODEX_MISSING_RECHECK_SECONDS:
                    return None
            else:
                try:
                    resolved_root = sessions_root.resolve()
                    resolved_path = cached_path.resolve()
                    if _is_within(resolved_path, resolved_root):
                        st = resolved_path.stat()
                        if st.st_mtime_ns == cached_mtime_ns and st.st_size == cached_size:
                            return dict(cached_ctx) if cached_ctx is not None else None
                        ctx, _ = _parse_codex_file_tail(resolved_path, st.st_mtime, need_ctx=True, need_rls=False)
                        with _codex_session_lock:
                            _codex_session_cache[key] = (resolved_path, st.st_mtime_ns, st.st_size, ctx, now_mono)
                        return dict(ctx) if ctx is not None else None
                except OSError:
                    pass

        path = _find_codex_session_file(sessions_root, cid.lower())
        if path is None:
            with _codex_session_lock:
                _codex_session_cache[key] = (None, 0, 0, None, now_mono)
            return None

        try:
            st = path.stat()
        except OSError:
            return None

        ctx, _ = _parse_codex_file_tail(path, st.st_mtime, need_ctx=True, need_rls=False)
        with _codex_session_lock:
            _codex_session_cache[key] = (path, st.st_mtime_ns, st.st_size, ctx, now_mono)
        return dict(ctx) if ctx is not None else None
    except Exception:
        return None


def parse_agy_transcript_tail_lines(
    lines: list[bytes],
    fallback_updated_at: str,
) -> dict[str, Any] | None:
    """Parse Antigravity transcript.jsonl tail lines (oldest->newest) for numeric context usage only."""
    for raw_line in reversed(lines):
        if b'"input_tokens"' not in raw_line:
            continue
        try:
            obj = json.loads(raw_line.decode("utf-8", errors="ignore"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        inp = _non_negative_int(obj.get("input_tokens"))
        if inp is None:
            continue
        cache_raw = obj.get("cache_read_tokens")
        cache_read = _non_negative_int(cache_raw) if cache_raw is not None else 0
        if cache_read is None:
            cache_read = 0
        used_tokens = inp + cache_read
        model_raw = obj.get("model")
        model = model_raw.strip()[:80] if isinstance(model_raw, str) and model_raw.strip() else None
        event_ts = _normalize_iso(obj.get("created_at")) or fallback_updated_at
        limit_tokens = _agy_context_limit_for_model(model)
        if limit_tokens is not None and limit_tokens > 0:
            remaining_tokens = max(0, limit_tokens - used_tokens)
            remaining_pct = _clamp_pct((remaining_tokens / limit_tokens) * 100.0)
        else:
            remaining_tokens = None
            remaining_pct = None
        return {
            "used_tokens": used_tokens,
            "limit_tokens": limit_tokens,
            "remaining_tokens": remaining_tokens,
            "remaining_pct": remaining_pct,
            "model": model,
            "updated_at": event_ts,
            "source": "agy_transcript",
        }
    return None


def _parse_agy_transcript_tail(path: Path, mtime_sec: float) -> dict[str, Any] | None:
    fallback_iso = _epoch_to_iso(mtime_sec) or db.utc_now_iso()
    lines = _read_tail_lines(path, _CODEX_TAIL_INITIAL_BYTES)
    ctx = parse_agy_transcript_tail_lines(lines, fallback_iso)
    if ctx is None:
        try:
            size = path.stat().st_size
        except OSError:
            return None
        if size > _CODEX_TAIL_INITIAL_BYTES:
            lines = _read_tail_lines(path, _CODEX_TAIL_MAX_BYTES)
            ctx = parse_agy_transcript_tail_lines(lines, fallback_iso)
    return ctx


def lookup_antigravity_session_context(conv_id: str) -> dict[str, Any] | None:
    """Return auto-detected context usage for a local Antigravity conversation UUID, or None."""
    try:
        cid = conv_id.strip()
        if not _UUID_RE.fullmatch(cid):
            return None
        brain_root = agy_brain_dir()
        if brain_root is None or not brain_root.is_dir():
            return None

        resolved_root = brain_root.resolve()
        key = (str(resolved_root), cid.lower())
        now_mono = time.monotonic()

        with _agy_session_lock:
            cached = _agy_session_cache.get(key)

        if cached is not None:
            cached_path, cached_mtime_ns, cached_size, cached_ctx, checked_mono = cached
            if cached_path is None:
                if now_mono - checked_mono < _CODEX_MISSING_RECHECK_SECONDS:
                    return None
            else:
                try:
                    if not cached_path.is_symlink():
                        resolved_path = cached_path.resolve()
                        if _is_within(resolved_path, resolved_root):
                            st = resolved_path.stat()
                            if st.st_mtime_ns == cached_mtime_ns and st.st_size == cached_size:
                                return dict(cached_ctx) if cached_ctx is not None else None
                            ctx = _parse_agy_transcript_tail(resolved_path, st.st_mtime)
                            with _agy_session_lock:
                                _agy_session_cache[key] = (resolved_path, st.st_mtime_ns, st.st_size, ctx, now_mono)
                            return dict(ctx) if ctx is not None else None
                except OSError:
                    pass

        cand = brain_root / cid / ".system_generated" / "logs" / "transcript.jsonl"
        if not cand.exists() or cand.is_symlink():
            with _agy_session_lock:
                _agy_session_cache[key] = (None, 0, 0, None, now_mono)
            return None
        try:
            resolved_path = cand.resolve()
            if not _is_within(resolved_path, resolved_root):
                with _agy_session_lock:
                    _agy_session_cache[key] = (None, 0, 0, None, now_mono)
                return None
            st = resolved_path.stat()
        except OSError:
            return None

        ctx = _parse_agy_transcript_tail(resolved_path, st.st_mtime)
        with _agy_session_lock:
            _agy_session_cache[key] = (resolved_path, st.st_mtime_ns, st.st_size, ctx, now_mono)
        return dict(ctx) if ctx is not None else None
    except Exception:
        return None


def fetch_antigravity_quota() -> dict[str, Any]:
    now_iso = db.utc_now_iso()
    base = {
        "platform": "antigravity",
        "label": "Antigravity",
        "available": False,
        "source": "agy_cli",
        "updated_at": now_iso,
        "error": None,
        "groups": [],
    }
    if not is_quota_enabled():
        base["error"] = "已禁用本地额度探测"
        return base

    if "CHATROOM_AGY_BIN" in os.environ:
        binary = os.environ["CHATROOM_AGY_BIN"].strip()
    else:
        binary = shutil.which("agy") or ""

    if not binary:
        base["error"] = "未检测到 agy CLI"
        return base

    bin_path = Path(binary)
    if not bin_path.is_file():
        resolved = shutil.which(binary)
        if not resolved:
            base["error"] = "agy CLI 不可用"
            return base
        bin_path = Path(resolved)

    env = os.environ.copy()
    env["PATH"] = str(bin_path.parent) + os.pathsep + env.get("PATH", os.defpath)
    try:
        proc = subprocess.run(
            [str(bin_path), "usage", "--json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=agy_timeout_seconds(),
            check=False,
        )
    except subprocess.TimeoutExpired:
        base["error"] = "查询 agy usage 超时"
        return base
    except OSError:
        base["error"] = "无法执行 agy CLI"
        return base

    if proc.returncode != 0 or not proc.stdout.strip():
        base["error"] = f"agy usage 查询失败 (exit {proc.returncode})"
        return base

    return parse_agy_usage_json(proc.stdout, now_iso=db.utc_now_iso())


def fetch_codex_quota() -> dict[str, Any]:
    now_iso = db.utc_now_iso()
    base: dict[str, Any] = {
        "platform": "codex",
        "label": "Codex",
        "available": False,
        "source": "codex_sessions",
        "updated_at": now_iso,
        "error": None,
        "plan_type": None,
        "groups": [],
    }
    sessions_root = codex_sessions_dir()
    if sessions_root is None or not sessions_root.is_dir():
        base["error"] = "未检测到本地 Codex 会话记录"
        return base

    recent_files = _iter_safe_codex_files(sessions_root)[:_CODEX_QUOTA_FILE_LIMIT]
    merged: dict[str, dict[str, Any]] = {}
    for mtime, path in recent_files:
        _, rls = _parse_codex_file_tail(path, mtime, need_ctx=False, need_rls=True)
        for lid, item in rls.items():
            existing = merged.get(lid)
            if existing is None:
                merged[lid] = item
            else:
                new_dt = db.parse_iso(item["updated_at"])
                old_dt = db.parse_iso(existing["updated_at"])
                if new_dt is not None and (old_dt is None or new_dt > old_dt):
                    merged[lid] = item

    if not merged:
        base["error"] = "本地 Codex 会话中暂无额度记录"
        return base

    ordered = sorted(
        merged.values(),
        key=lambda x: (0 if x["limit_id"].lower() == "codex" else 1, x["name"].lower()),
    )
    latest_ts = max(
        (item["updated_at"] for item in ordered if item.get("updated_at")),
        key=lambda s: db.parse_iso(s) or datetime.min.replace(tzinfo=timezone.utc),
        default=now_iso,
    )
    plan_type = next((item["plan_type"] for item in ordered if item.get("plan_type")), None)
    base["available"] = True
    base["updated_at"] = latest_ts
    base["plan_type"] = plan_type
    base["groups"] = [
        {
            "id": _slugify(item["limit_id"]),
            "name": item["name"],
            "buckets": item["buckets"],
        }
        for item in ordered
    ]
    return base


CLAUDE_QUOTA_FILE = "claude-quota.json"
_claude_write_lock = threading.Lock()
# Windows that reset on a fixed schedule; the 5-hour window instead restarts at the first use after a reset.
_CLAUDE_FIXED_PERIODS = {"weekly": timedelta(days=7)}


def _claude_now() -> datetime:
    return datetime.now(timezone.utc)


def _roll_claude_bucket(bucket: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Claude limits are pushed, not polled: once a stored reset time passes, that window has emptied.

    Show it as fully available (an estimate until the next report, since a session that does not report
    may have used it since). A weekly reset moves to its next weekly slot; a 5-hour window's next reset is
    unknown until something uses it, so it is cleared.
    """
    reset_iso = bucket.get("reset_time")
    reset = db.parse_iso(reset_iso) if isinstance(reset_iso, str) else None
    if reset is None:
        return bucket
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=timezone.utc)
    if reset > now:
        return bucket
    out = dict(bucket, remaining_pct=100.0, estimated=True)
    period = _CLAUDE_FIXED_PERIODS.get(str(bucket.get("window") or ""))
    if period:
        steps = int((now - reset) / period) + 1
        out["reset_time"] = _normalize_iso((reset + steps * period).isoformat())
    else:
        out["reset_time"] = None
    return out


def _claude_quota_path() -> Path:
    return config.DATA_DIR / CLAUDE_QUOTA_FILE


def store_claude_quota(plan: str | None, source: str, buckets: list[dict[str, Any]]) -> dict[str, Any]:
    """Normalize and persist a Claude plan-limit report; returns the resulting provider payload.

    Each bucket is {window, label?, used_pct, reset_time?}. Reported order is kept within a window rank,
    so "Weekly · all models" stays ahead of a per-model weekly limit.
    """
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for idx, b in enumerate(buckets):
        used = _finite_float(b.get("used_pct"))
        if used is None:
            continue
        win, default_label, rank = _window_meta(str(b.get("window") or ""))
        label = str(b.get("label") or "").strip()[:80] or default_label
        bid = f"claude-{win}" if label == default_label else f"claude-{win}-{_slugify(label)}"
        while bid in seen_ids:
            bid += "-x"
        seen_ids.add(bid)
        ranked.append(
            (
                rank,
                idx,
                {
                    "id": bid,
                    "window": win,
                    "label": label,
                    "remaining_pct": _clamp_pct(100.0 - used),
                    "reset_time": _normalize_iso(b.get("reset_time")),
                },
            )
        )
    ranked.sort(key=lambda item: (item[0], item[1]))
    plan_name = (plan or "").strip()[:40] or None
    path = _claude_quota_path()
    if plan_name is None:
        # The mod sees the windows but not the plan's name: keep the one an earlier report gave.
        try:
            previous = json.loads(path.read_text(encoding="utf-8"))
            plan_name = previous.get("plan") if isinstance(previous, dict) else None
        except (OSError, ValueError):
            plan_name = None
    record = {
        "plan": plan_name,
        "source": (source or "").strip()[:40] or "reported",
        "updated_at": db.utc_now_iso(),
        "buckets": [b for _, _, b in ranked],
    }
    with _claude_write_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    return fetch_claude_quota()


def fetch_claude_quota() -> dict[str, Any]:
    base: dict[str, Any] = {
        "platform": "claude",
        "label": "Claude",
        "available": False,
        "source": "claude_report",
        "updated_at": db.utc_now_iso(),
        "error": None,
        "plan_type": None,
        "groups": [],
    }
    if not is_quota_enabled():
        base["error"] = "已禁用本地额度探测"
        return base
    try:
        record = json.loads(_claude_quota_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        base["error"] = "尚未收到 Claude 额度上报"
        return base
    except (OSError, ValueError):
        base["error"] = "Claude 额度记录无法读取"
        return base
    buckets = record.get("buckets") if isinstance(record, dict) else None
    if not isinstance(buckets, list) or not buckets:
        base["error"] = "Claude 额度上报中没有额度数据"
        return base
    base["available"] = True
    base["source"] = str(record.get("source") or "reported")
    base["updated_at"] = _normalize_iso(record.get("updated_at")) or base["updated_at"]
    base["plan_type"] = record.get("plan") or None
    now = _claude_now()
    rolled = [_roll_claude_bucket(b, now) if isinstance(b, dict) else b for b in buckets]
    base["groups"] = [{"id": "claude", "name": "Claude", "buckets": rolled}]
    return base


def _safe_provider_result(
    fut: Any,
    *,
    platform: str,
    label: str,
    source: str,
) -> dict[str, Any]:
    try:
        res = fut.result()
        if isinstance(res, dict):
            return res
    except Exception:
        pass
    out: dict[str, Any] = {
        "platform": platform,
        "label": label,
        "available": False,
        "source": source,
        "updated_at": db.utc_now_iso(),
        "error": f"{label} 额度采集异常",
        "groups": [],
    }
    if platform == "codex":
        out["plan_type"] = None
    return out


_NON_TRANSIENT_AGY_ERRORS = frozenset({"未检测到 agy CLI", "已禁用本地额度探测"})


def _has_transient_probe_error(providers: list[dict[str, Any]]) -> bool:
    for p in providers:
        if p.get("platform") == "antigravity" and not p.get("available"):
            err = str(p.get("error") or "").strip()
            if err and err not in _NON_TRANSIENT_AGY_ERRORS:
                return True
    return False


def get_quota_snapshot(force_refresh: bool = False) -> dict[str, Any]:
    """Return cached or freshly probed platform quotas (thread-safe singleflight)."""
    global _quota_cache, _quota_cache_monotonic, _quota_cache_ttl
    ttl = quota_ttl_seconds()
    entered_mono = time.monotonic()

    with _quota_lock:
        now_mono = time.monotonic()
        effective_ttl = min(ttl, _quota_cache_ttl)
        if not force_refresh and _quota_cache is not None and (now_mono - _quota_cache_monotonic) < effective_ttl:
            return _quota_cache
        if force_refresh and _quota_cache is not None and _quota_cache_monotonic >= entered_mono:
            return _quota_cache

        with ThreadPoolExecutor(max_workers=2) as pool:
            agy_fut = pool.submit(fetch_antigravity_quota)
            codex_fut = pool.submit(fetch_codex_quota)
            providers = [
                _safe_provider_result(
                    agy_fut, platform="antigravity", label="Antigravity", source="agy_cli"
                ),
                _safe_provider_result(
                    codex_fut, platform="codex", label="Codex", source="codex_sessions"
                ),
            ]

        snapshot_ttl = (
            min(ttl, _QUOTA_TRANSIENT_ERROR_TTL_SECONDS)
            if _has_transient_probe_error(providers)
            else ttl
        )
        snapshot = {
            "fetched_at": db.utc_now_iso(),
            "cache_ttl_seconds": int(snapshot_ttl),
            "providers": providers,
        }
        _quota_cache = snapshot
        _quota_cache_monotonic = time.monotonic()
        _quota_cache_ttl = snapshot_ttl
        return snapshot


def get_quota_snapshot_with_claude(force_refresh: bool = False) -> dict[str, Any]:
    """The cached probe snapshot plus the Claude report, which is read fresh on every call (a small local file)."""
    snapshot = get_quota_snapshot(force_refresh)
    try:
        claude = fetch_claude_quota()
    except Exception:
        claude = {
            "platform": "claude",
            "label": "Claude",
            "available": False,
            "source": "claude_report",
            "updated_at": db.utc_now_iso(),
            "error": "Claude 额度采集异常",
            "plan_type": None,
            "groups": [],
        }
    return {**snapshot, "providers": [*snapshot.get("providers", []), claude]}
