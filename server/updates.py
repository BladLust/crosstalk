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
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import config, db

DEFAULT_FETCH_TIMEOUT_SECONDS = 12.0
DEFAULT_BUILD_TIMEOUT_SECONDS = 120.0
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

        can_apply, block_en, block_zh = _assess_apply_eligibility(
            root,
            remote_branch=remote_branch,
            remote_ref=remote_ref,
            ref_to_compare=ref_to_compare,
        )
        base["can_apply"] = bool(can_apply and ahead_count > 0)
        base["apply_block_reason_en"] = None if ahead_count == 0 else block_en
        base["apply_block_reason_zh"] = None if ahead_count == 0 else block_zh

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


def _assess_apply_eligibility(
    root: Path,
    *,
    remote_branch: str,
    remote_ref: str,
    ref_to_compare: str,
) -> tuple[bool, str | None, str | None]:
    branch_proc = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_dir=root, timeout=3.0)
    branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""
    if not branch or branch == "HEAD":
        return (
            False,
            f"HEAD is detached — switch to '{remote_branch}' to use one-click update.",
            f"当前处于游离 HEAD 状态，请先切换到 {remote_branch} 分支再使用一键更新。",
        )
    if branch != remote_branch:
        return (
            False,
            f"Current branch is '{branch}' (one-click update only runs on '{remote_branch}').",
            f"当前在 {branch} 分支（一键安全更新仅允许在 {remote_branch} 分支执行）。",
        )
    status_proc = _run_git(["status", "--porcelain"], repo_dir=root, timeout=5.0)
    if status_proc.returncode != 0 or status_proc.stdout.strip():
        return (
            False,
            "Working tree has uncommitted changes — commit or stash before updating.",
            "工作区存在未提交改动，请先提交或暂存后再更新。",
        )
    ff_proc = _run_git(["merge-base", "--is-ancestor", "HEAD", ref_to_compare], repo_dir=root, timeout=5.0)
    if ff_proc.returncode != 0:
        return (
            False,
            f"Local branch has diverged from {remote_ref} (fast-forward not possible).",
            f"本地分支与 {remote_ref} 已分叉，无法安全快进合并。",
        )
    return True, None, None


def _find_npm_bin() -> str | None:
    found = shutil.which("npm")
    if found:
        return found
    candidates = [
        Path("/opt/homebrew/bin/npm"),
        Path("/usr/local/bin/npm"),
    ]
    nvm_dir = Path.home() / ".nvm" / "versions" / "node"
    if nvm_dir.is_dir():
        for node_ver in sorted(nvm_dir.iterdir(), reverse=True):
            candidates.append(node_ver / "bin" / "npm")
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def apply_remote_updates(
    *,
    repo_dir: Path | None = None,
    fetch_timeout: float = DEFAULT_FETCH_TIMEOUT_SECONDS,
    build_timeout: float = DEFAULT_BUILD_TIMEOUT_SECONDS,
    skip_web_build: bool = False,
) -> dict[str, Any]:
    """Safely fast-forward the release branch on a clean working tree and rebuild web assets if needed."""
    root = (repo_dir or config.PROJECT_ROOT).resolve()
    base: dict[str, Any] = {
        "ok": False,
        "updated": False,
        "up_to_date": False,
        "previous_sha": None,
        "current_sha": None,
        "branch": None,
        "remote_ref": None,
        "commits_applied": 0,
        "web_changed": False,
        "web_rebuilt": False,
        "backend_changed": False,
        "deps_changed": False,
        "restart_required": False,
        "build_error": None,
        "error": None,
        "error_zh": None,
    }
    try:
        head_proc = _run_git(["rev-parse", "--short=7", "HEAD"], repo_dir=root, timeout=3.0)
        if head_proc.returncode != 0 or not head_proc.stdout.strip():
            base["error"] = "Not a git repository"
            base["error_zh"] = "当前目录不是 Git 仓库"
            return base
        prev_sha = head_proc.stdout.strip()[:7]
        base["previous_sha"] = prev_sha
        base["current_sha"] = prev_sha

        branch_proc = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_dir=root, timeout=3.0)
        base["branch"] = branch_proc.stdout.strip() if branch_proc.returncode == 0 else None

        target = _resolve_remote_target(root)
        if target is None:
            base["error"] = "No git remote configured"
            base["error_zh"] = "未配置 Git 远程仓库"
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
            msg = detail[-1][:200] if detail else "Failed to reach remote repository"
            base["error"] = msg
            base["error_zh"] = f"无法连接远程仓库：{msg}"
            return base

        ref_to_compare = remote_ref
        ref_sha_proc = _run_git(["rev-parse", "--short=7", ref_to_compare], repo_dir=root, timeout=3.0)
        if ref_sha_proc.returncode != 0:
            ref_to_compare = "FETCH_HEAD"
            ref_sha_proc = _run_git(["rev-parse", "--short=7", ref_to_compare], repo_dir=root, timeout=3.0)
            if ref_sha_proc.returncode != 0:
                base["error"] = f"Remote ref not found: {remote_ref}"
                base["error_zh"] = f"未找到远程分支引用：{remote_ref}"
                return base

        can_apply, block_en, block_zh = _assess_apply_eligibility(
            root,
            remote_branch=remote_branch,
            remote_ref=remote_ref,
            ref_to_compare=ref_to_compare,
        )
        if not can_apply:
            base["error"] = block_en
            base["error_zh"] = block_zh
            return base

        count_proc = _run_git(
            ["rev-list", "--no-merges", "--count", f"HEAD..{ref_to_compare}"],
            repo_dir=root,
            timeout=5.0,
        )
        ahead_count = (
            int(count_proc.stdout.strip())
            if count_proc.returncode == 0 and count_proc.stdout.strip().isdigit()
            else 0
        )
        if ahead_count == 0:
            base["ok"] = True
            base["up_to_date"] = True
            return base

        diff_proc = _run_git(
            ["diff", "--name-only", f"HEAD..{ref_to_compare}"],
            repo_dir=root,
            timeout=5.0,
        )
        changed_files = [ln.strip() for ln in (diff_proc.stdout or "").splitlines() if ln.strip()]
        web_changed = any(p.startswith("web/") for p in changed_files)
        web_deps_changed = any(p in {"web/package.json", "web/package-lock.json"} for p in changed_files)
        deps_changed = any(p in {"pyproject.toml", "uv.lock"} for p in changed_files)
        backend_changed = deps_changed or any(
            p.startswith("server/") or p.startswith("cli/") for p in changed_files
        )

        merge_proc = _run_git(["merge", "--ff-only", ref_to_compare], repo_dir=root, timeout=15.0)
        if merge_proc.returncode != 0:
            detail = (merge_proc.stderr or merge_proc.stdout or "").strip().splitlines()
            msg = detail[-1][:200] if detail else "Fast-forward merge failed"
            base["error"] = msg
            base["error_zh"] = f"快进合并失败：{msg}"
            return base

        new_sha_proc = _run_git(["rev-parse", "--short=7", "HEAD"], repo_dir=root, timeout=3.0)
        new_sha = new_sha_proc.stdout.strip()[:7] if new_sha_proc.returncode == 0 else prev_sha

        # Record the completed merge immediately so any subsequent npm timeout/failure
        # still reports the true updated HEAD and restart requirement accurately.
        base.update(
            {
                "ok": True,
                "updated": True,
                "up_to_date": False,
                "current_sha": new_sha,
                "commits_applied": ahead_count,
                "web_changed": web_changed,
                "web_rebuilt": False,
                "backend_changed": backend_changed,
                "deps_changed": deps_changed,
                "restart_required": backend_changed,
                "build_error": None,
            }
        )

        web_rebuilt = False
        build_error: str | None = None
        web_dir = root / "web"
        if web_changed and not skip_web_build and (web_dir / "package.json").is_file():
            npm_bin = _find_npm_bin()
            if not npm_bin:
                build_error = "npm not found in PATH — run `cd web && npm run build` manually."
            elif not (web_dir / "node_modules").is_dir():
                build_error = "web/node_modules missing — run `cd web && npm install && npm run build`."
            else:
                build_env = os.environ.copy()
                npm_dir = str(Path(npm_bin).parent)
                build_env["PATH"] = f"{npm_dir}:{build_env.get('PATH', '')}"
                if web_deps_changed:
                    try:
                        inst = subprocess.run(
                            [npm_bin, "install", "--no-audit", "--no-fund"],
                            cwd=str(web_dir),
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            env=build_env,
                            timeout=build_timeout,
                            check=False,
                        )
                        if inst.returncode != 0:
                            tail = (inst.stderr or inst.stdout or "").strip().splitlines()
                            build_error = (
                                f"npm install failed: {tail[-1][:180]}"
                                if tail
                                else "npm install failed"
                            )
                    except subprocess.TimeoutExpired:
                        build_error = (
                            f"npm install timed out after {int(build_timeout)}s — "
                            "run `cd web && npm install && npm run build` manually."
                        )
                    except (OSError, subprocess.SubprocessError) as ex:
                        build_error = f"npm install failed: {ex}"
                if build_error is None:
                    try:
                        bld = subprocess.run(
                            [npm_bin, "run", "build"],
                            cwd=str(web_dir),
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            env=build_env,
                            timeout=build_timeout,
                            check=False,
                        )
                        if bld.returncode == 0:
                            web_rebuilt = True
                        else:
                            tail = (bld.stderr or bld.stdout or "").strip().splitlines()
                            build_error = (
                                f"npm run build failed: {tail[-1][:180]}"
                                if tail
                                else "npm run build failed"
                            )
                    except subprocess.TimeoutExpired:
                        build_error = (
                            f"npm run build timed out after {int(build_timeout)}s — "
                            "run `cd web && npm run build` manually."
                        )
                    except (OSError, subprocess.SubprocessError) as ex:
                        build_error = f"npm run build failed: {ex}"

        base["web_rebuilt"] = web_rebuilt
        base["build_error"] = build_error
        return base
    except subprocess.TimeoutExpired:
        base["error"] = "Timed out while applying updates"
        base["error_zh"] = "更新超时，请稍后重试或手动在终端更新"
        return base
    except (OSError, subprocess.SubprocessError) as ex:
        base["error"] = str(ex)
        base["error_zh"] = str(ex)
        return base
