"""Git-based release notes and read-only remote update checker.

Design goals:
- Instantaneous local display: `get_local_updates()` reads only local `.git` history
  and `docs/release-notes.json` (no network call).
- Non-destructive update check: `check_remote_updates()` runs a bounded read-only
  `git fetch` and inspects `HEAD..origin/<branch>` purely from git objects. It NEVER
  auto-pulls, merges, resets, or touches the working tree.
- Human-readable messages: prefers `Release-Note-EN:` / `Release-Note-ZH:` / `Release-Note:`
  trailers authored in commits, falls back to `docs/release-notes.json` (both local and
  from the fetched remote ref), and finally cleanly humanizes conventional commit subjects.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from . import config, db

DEFAULT_FETCH_TIMEOUT_SECONDS = 12.0
DEFAULT_INSTALLED_LIMIT = 15
DEFAULT_UNINSTALLED_LIMIT = 30

_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"
_CONVENTIONAL_RE = re.compile(
    r"^(?P<type>feat|fix|docs|refactor|perf|chore|style|test|build|ci)(?:\([^)]+\))?!?:\s*(?P<rest>.+)$",
    re.IGNORECASE,
)
_RELEASE_NOTE_RE = re.compile(
    r"^Release-Note(?:-(?P<lang>EN|ZH))?:\s*(?P<text>.+?)\s*$",
    re.IGNORECASE,
)


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _run_git(
    args: list[str],
    *,
    repo_dir: Path,
    timeout: float = 5.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_git_env(),
        timeout=timeout,
        check=False,
    )


def _tag_from_subject(subject: str) -> str:
    m = _CONVENTIONAL_RE.match(subject.strip())
    if not m:
        return "improvement"
    ctype = m.group("type").lower()
    if ctype == "feat":
        return "feature"
    if ctype == "fix":
        return "fix"
    if ctype == "docs":
        return "docs"
    return "improvement"


def _humanize_subject(subject: str) -> str:
    s = subject.strip()
    m = _CONVENTIONAL_RE.match(s)
    if m:
        s = m.group("rest").strip()
    if s and s[0].islower():
        s = s[0].upper() + s[1:]
    return s


def parse_commit_release_notes(body: str) -> tuple[str | None, str | None]:
    """Extract optional (note_en, note_zh) from Release-Note trailers in a commit body."""
    en_parts: list[str] = []
    zh_parts: list[str] = []
    generic_parts: list[str] = []
    for raw_line in (body or "").splitlines():
        m = _RELEASE_NOTE_RE.match(raw_line.strip())
        if not m:
            continue
        lang = (m.group("lang") or "").upper()
        text = m.group("text").strip()
        if not text:
            continue
        if lang == "EN":
            en_parts.append(text)
        elif lang == "ZH":
            zh_parts.append(text)
        else:
            generic_parts.append(text)

    note_en = " ".join(en_parts) or (" ".join(generic_parts) if generic_parts else None)
    note_zh = " ".join(zh_parts) or (" ".join(generic_parts) if generic_parts else None)
    return note_en, note_zh


def _load_local_release_notes_map(repo_dir: Path) -> dict[str, dict[str, str]]:
    path = repo_dir / "docs" / "release-notes.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_ref_release_notes_map(repo_dir: Path, ref: str) -> dict[str, dict[str, str]]:
    try:
        proc = _run_git(["show", f"{ref}:docs/release-notes.json"], repo_dir=repo_dir, timeout=4.0)
        if proc.returncode != 0 or not proc.stdout.strip():
            return {}
        data = json.loads(proc.stdout)
        return data if isinstance(data, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _read_commits(
    repo_dir: Path,
    rev_spec: str,
    *,
    limit: int,
    installed: bool,
    notes_map: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    fmt = f"%H{_FIELD_SEP}%h{_FIELD_SEP}%cI{_FIELD_SEP}%s{_FIELD_SEP}%b{_RECORD_SEP}"
    proc = _run_git(
        ["log", "--no-merges", f"-n{max(1, limit)}", f"--format={fmt}", rev_spec],
        repo_dir=repo_dir,
        timeout=5.0,
    )
    if proc.returncode != 0 or not proc.stdout:
        return []

    items: list[dict[str, Any]] = []
    for rec in proc.stdout.split(_RECORD_SEP):
        rec = rec.strip("\r\n")
        if not rec:
            continue
        parts = rec.split(_FIELD_SEP, 4)
        if len(parts) < 4:
            continue
        full_sha = parts[0].strip()
        short_sha = parts[1].strip()[:7] or full_sha[:7]
        committed_at = parts[2].strip()
        subject = parts[3].strip()
        body = parts[4] if len(parts) >= 5 else ""

        trailer_en, trailer_zh = parse_commit_release_notes(body)
        catalog_entry = notes_map.get(short_sha) or notes_map.get(full_sha) or {}
        cat_en = str(catalog_entry.get("en") or "").strip() or None
        cat_zh = str(catalog_entry.get("zh") or "").strip() or None
        cat_tag = str(catalog_entry.get("tag") or "").strip().lower() or None

        fallback = _humanize_subject(subject)
        note_en = trailer_en or cat_en or trailer_zh or cat_zh or fallback
        note_zh = trailer_zh or cat_zh or trailer_en or cat_en or fallback
        tag = cat_tag if cat_tag in {"feature", "fix", "docs", "improvement"} else _tag_from_subject(subject)

        items.append(
            {
                "sha": short_sha,
                "date": committed_at,
                "tag": tag,
                "note_en": note_en,
                "note_zh": note_zh,
                "subject": subject,
                "installed": installed,
            }
        )
    return items


def _resolve_remote_target(repo_dir: Path) -> tuple[str, str, str] | None:
    """Return (remote_name, remote_branch, remote_ref) such as ('origin', 'main', 'origin/main')."""
    # Prefer origin/main when origin exists (canonical release branch for Crosstalk)
    origin_url = _run_git(["remote", "get-url", "origin"], repo_dir=repo_dir, timeout=3.0)
    if origin_url.returncode == 0 and origin_url.stdout.strip():
        # Check if origin/HEAD points to a default branch, otherwise use main
        head_ref = _run_git(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], repo_dir=repo_dir, timeout=3.0)
        if head_ref.returncode == 0 and head_ref.stdout.strip().startswith("origin/"):
            full_ref = head_ref.stdout.strip()
            branch = full_ref.split("/", 1)[1]
            return "origin", branch, full_ref
        return "origin", "main", "origin/main"

    # Fallback to configured upstream tracking branch if no 'origin' remote exists
    up = _run_git(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], repo_dir=repo_dir, timeout=3.0)
    if up.returncode == 0 and "/" in up.stdout.strip():
        full_ref = up.stdout.strip()
        remote_name, branch = full_ref.split("/", 1)
        return remote_name, branch, full_ref
    return None


def get_local_updates(
    *,
    repo_dir: Path | None = None,
    limit: int = DEFAULT_INSTALLED_LIMIT,
) -> dict[str, Any]:
    """Read local installed commit history immediately without any network call."""
    root = (repo_dir or config.PROJECT_ROOT).resolve()
    base: dict[str, Any] = {
        "available": False,
        "current_sha": None,
        "branch": None,
        "remote_ref": None,
        "installed": [],
        "error": None,
    }
    try:
        sha_proc = _run_git(["rev-parse", "--short=7", "HEAD"], repo_dir=root, timeout=3.0)
        if sha_proc.returncode != 0 or not sha_proc.stdout.strip():
            base["error"] = "Not a git repository"
            return base
        branch_proc = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_dir=root, timeout=3.0)
        target = _resolve_remote_target(root)
        notes_map = _load_local_release_notes_map(root)
        installed = _read_commits(root, "HEAD", limit=limit, installed=True, notes_map=notes_map)
        base["available"] = True
        base["current_sha"] = sha_proc.stdout.strip()[:7]
        base["branch"] = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None
        base["remote_ref"] = target[2] if target else None
        base["installed"] = installed
        return base
    except (OSError, subprocess.SubprocessError) as ex:
        base["error"] = str(ex)
        return base


def check_remote_updates(
    *,
    repo_dir: Path | None = None,
    limit: int = DEFAULT_UNINSTALLED_LIMIT,
    fetch_timeout: float = DEFAULT_FETCH_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Fetch remote refs (read-only; never pulls/merges) and list commits ahead of HEAD."""
    root = (repo_dir or config.PROJECT_ROOT).resolve()
    checked_at = db.utc_now_iso()
    base: dict[str, Any] = {
        "checked_at": checked_at,
        "remote_ref": None,
        "remote_sha": None,
        "ahead_count": 0,
        "up_to_date": True,
        "uninstalled": [],
        "error": None,
    }
    try:
        head_proc = _run_git(["rev-parse", "--short=7", "HEAD"], repo_dir=root, timeout=3.0)
        if head_proc.returncode != 0:
            base["error"] = "Not a git repository"
            return base

        target = _resolve_remote_target(root)
        if target is None:
            base["error"] = "No git remote configured"
            return base
        remote_name, remote_branch, remote_ref = target
        base["remote_ref"] = remote_ref

        fetch_proc = _run_git(
            ["fetch", "--no-tags", "--quiet", remote_name, remote_branch],
            repo_dir=root,
            timeout=fetch_timeout,
        )
        if fetch_proc.returncode != 0:
            detail = (fetch_proc.stderr or "").strip().splitlines()
            base["error"] = detail[-1][:200] if detail else "Failed to reach remote repository"
            return base

        # Verify remote ref resolves (handle explicit remote_name/remote_branch or FETCH_HEAD fallback)
        ref_to_compare = remote_ref
        ref_sha_proc = _run_git(["rev-parse", "--short=7", ref_to_compare], repo_dir=root, timeout=3.0)
        if ref_sha_proc.returncode != 0:
            ref_to_compare = "FETCH_HEAD"
            ref_sha_proc = _run_git(["rev-parse", "--short=7", ref_to_compare], repo_dir=root, timeout=3.0)
            if ref_sha_proc.returncode != 0:
                base["error"] = f"Remote ref not found: {remote_ref}"
                return base
        base["remote_sha"] = ref_sha_proc.stdout.strip()[:7]

        count_proc = _run_git(
            ["rev-list", "--no-merges", "--count", f"HEAD..{ref_to_compare}"],
            repo_dir=root,
            timeout=5.0,
        )
        ahead_count = int(count_proc.stdout.strip()) if count_proc.returncode == 0 and count_proc.stdout.strip().isdigit() else 0
        base["ahead_count"] = ahead_count
        base["up_to_date"] = ahead_count == 0

        if ahead_count > 0:
            merged_notes = dict(_load_local_release_notes_map(root))
            merged_notes.update(_load_ref_release_notes_map(root, ref_to_compare))
            base["uninstalled"] = _read_commits(
                root,
                f"HEAD..{ref_to_compare}",
                limit=limit,
                installed=False,
                notes_map=merged_notes,
            )
        return base
    except subprocess.TimeoutExpired:
        base["error"] = "Timed out checking remote repository"
        return base
    except (OSError, subprocess.SubprocessError) as ex:
        base["error"] = str(ex)
        return base
