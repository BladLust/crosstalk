from __future__ import annotations

import json
import subprocess
from pathlib import Path

from server import updates


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Bot")
    _git(repo, "config", "user.email", "test@example.com")


def test_parse_commit_release_notes_trailers():
    body = (
        "Technical details here.\n\n"
        "Release-Note-EN: Added instant update checking.\n"
        "Release-Note-ZH: 新增秒开更新检查弹窗。\n"
    )
    en, zh = updates.parse_commit_release_notes(body)
    assert en == "Added instant update checking."
    assert zh == "新增秒开更新检查弹窗。"

    single_en, single_zh = updates.parse_commit_release_notes("Release-Note: One-line summary")
    assert single_en == "One-line summary"
    assert single_zh == "One-line summary"


def test_local_updates_and_non_destructive_remote_check(tmp_path: Path):
    origin = tmp_path / "origin.git"
    upstream_work = tmp_path / "upstream_work"
    local_repo = tmp_path / "local_repo"

    _git(tmp_path, "init", "--bare", str(origin))
    _init_repo(upstream_work)
    _git(upstream_work, "remote", "add", "origin", str(origin))

    # Commit 1: base commit with note in docs/release-notes.json
    (upstream_work / "app.txt").write_text("v1\n", encoding="utf-8")
    _git(upstream_work, "add", "app.txt")
    _git(upstream_work, "commit", "-m", "feat(core): initial version")
    sha1 = _git(upstream_work, "rev-parse", "--short=7", "HEAD")

    (upstream_work / "docs").mkdir()
    (upstream_work / "docs" / "release-notes.json").write_text(
        json.dumps({sha1: {"tag": "feature", "en": "First release.", "zh": "首个版本。"}}),
        encoding="utf-8",
    )
    _git(upstream_work, "add", "docs/release-notes.json")
    _git(
        upstream_work,
        "commit",
        "-m",
        "docs: add release notes\n\nRelease-Note-EN: Added curated changelog notes.\nRelease-Note-ZH: 补充人类可读更新说明。",
    )
    _git(upstream_work, "push", "-u", "origin", "main")

    # Clone into local_repo (at Commit 2)
    _git(tmp_path, "clone", str(origin), str(local_repo))
    local_head_before = _git(local_repo, "rev-parse", "HEAD")

    # Local check returns installed commits immediately without touching remote
    local_res = updates.get_local_updates(repo_dir=local_repo, limit=10)
    assert local_res["available"] is True
    assert local_res["branch"] == "main"
    assert len(local_res["installed"]) == 2
    assert local_res["installed"][0]["note_en"] == "Added curated changelog notes."
    assert local_res["installed"][0]["note_zh"] == "补充人类可读更新说明。"
    assert local_res["installed"][1]["note_en"] == "First release."
    assert local_res["installed"][1]["note_zh"] == "首个版本。"

    # Push 2 new commits to origin from upstream_work (NOT pulled into local_repo!)
    (upstream_work / "app.txt").write_text("v2\n", encoding="utf-8")
    _git(upstream_work, "add", "app.txt")
    _git(
        upstream_work,
        "commit",
        "-m",
        "feat(ui): bright update badge\n\nRelease-Note-EN: Added bright update indicator.\nRelease-Note-ZH: 新增高亮更新角标。",
    )
    (upstream_work / "app.txt").write_text("v3\n", encoding="utf-8")
    _git(upstream_work, "add", "app.txt")
    _git(upstream_work, "commit", "-m", "fix(sync): stabilize websocket reconnect")
    _git(upstream_work, "push", "origin", "main")

    # Remote check must report 2 uninstalled commits ahead AND never auto-pull or alter HEAD/working tree
    remote_res = updates.check_remote_updates(repo_dir=local_repo, limit=10)
    assert remote_res["error"] is None
    assert remote_res["up_to_date"] is False
    assert remote_res["ahead_count"] == 2
    assert len(remote_res["uninstalled"]) == 2
    assert remote_res["uninstalled"][0]["installed"] is False
    assert remote_res["uninstalled"][0]["tag"] == "fix"
    assert remote_res["uninstalled"][0]["note_en"] == "Stabilize websocket reconnect"
    assert remote_res["uninstalled"][1]["note_en"] == "Added bright update indicator."
    assert remote_res["uninstalled"][1]["note_zh"] == "新增高亮更新角标。"

    # Strictly verify NO auto-update happened
    assert _git(local_repo, "rev-parse", "HEAD") == local_head_before
    assert (local_repo / "app.txt").read_text(encoding="utf-8") == "v1\n"
    assert remote_res["can_apply"] is True
    assert remote_res["apply_block_reason_en"] is None

    # Refuses when working tree is dirty
    (local_repo / "app.txt").write_text("dirty\n", encoding="utf-8")
    dirty_res = updates.apply_remote_updates(repo_dir=local_repo, skip_web_build=True)
    assert dirty_res["ok"] is False
    assert dirty_res["updated"] is False
    assert "uncommitted" in (dirty_res["error"] or "").lower()
    _git(local_repo, "checkout", "--", "app.txt")

    # Refuses when on non-release branch (e.g. develop)
    _git(local_repo, "checkout", "-b", "develop")
    dev_check = updates.check_remote_updates(repo_dir=local_repo, limit=10)
    assert dev_check["can_apply"] is False
    assert "develop" in (dev_check["apply_block_reason_en"] or "")
    dev_apply = updates.apply_remote_updates(repo_dir=local_repo, skip_web_build=True)
    assert dev_apply["ok"] is False
    assert dev_apply["updated"] is False
    _git(local_repo, "checkout", "main")
    _git(local_repo, "branch", "-D", "develop")

    # Add a backend file change upstream so restart_required is detected
    (upstream_work / "server").mkdir()
    (upstream_work / "server" / "dummy.py").write_text("x = 1\n", encoding="utf-8")
    _git(upstream_work, "add", "server/dummy.py")
    _git(upstream_work, "commit", "-m", "fix(server): dummy update")
    _git(upstream_work, "push", "origin", "main")

    # Clean main clone fast-forwards cleanly
    apply_res = updates.apply_remote_updates(repo_dir=local_repo, skip_web_build=True)
    assert apply_res["ok"] is True
    assert apply_res["updated"] is True
    assert apply_res["commits_applied"] == 3
    assert apply_res["backend_changed"] is True
    assert apply_res["restart_required"] is True
    assert (local_repo / "app.txt").read_text(encoding="utf-8") == "v3\n"
    assert (local_repo / "server" / "dummy.py").is_file()

    # Re-applying when already up-to-date is a clean no-op
    noop_res = updates.apply_remote_updates(repo_dir=local_repo, skip_web_build=True)
    assert noop_res["ok"] is True
    assert noop_res["updated"] is False
    assert noop_res["up_to_date"] is True

    # Diverged local commit refuses non-ff merge cleanly
    (local_repo / "local_only.txt").write_text("local\n", encoding="utf-8")
    _git(local_repo, "add", "local_only.txt")
    _git(local_repo, "commit", "-m", "feat: local diverged commit")
    (upstream_work / "app.txt").write_text("v4\n", encoding="utf-8")
    _git(upstream_work, "add", "app.txt")
    _git(upstream_work, "commit", "-m", "feat: upstream diverged commit")
    _git(upstream_work, "push", "origin", "main")
    div_res = updates.apply_remote_updates(repo_dir=local_repo, skip_web_build=True)
    assert div_res["ok"] is False
    assert div_res["updated"] is False
    assert "diverged" in (div_res["error"] or "").lower()


def test_apply_remote_updates_preserves_merged_state_on_npm_timeout(tmp_path: Path, monkeypatch):
    origin = tmp_path / "origin.git"
    upstream = tmp_path / "upstream"
    local_repo = tmp_path / "local"

    _git(tmp_path, "init", "--bare", str(origin))
    _init_repo(upstream)
    _git(upstream, "remote", "add", "origin", str(origin))

    (upstream / "web").mkdir()
    (upstream / "web" / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
    _git(upstream, "add", "web/package.json")
    _git(upstream, "commit", "-m", "feat(web): init")
    _git(upstream, "push", "-u", "origin", "main")

    _git(tmp_path, "clone", str(origin), str(local_repo))
    (local_repo / "web" / "node_modules").mkdir()
    prev_sha = _git(local_repo, "rev-parse", "--short=7", "HEAD")

    # Upstream adds both web and backend changes
    (upstream / "web" / "index.ts").write_text("export const v = 2;\n", encoding="utf-8")
    (upstream / "server").mkdir()
    (upstream / "server" / "mod.py").write_text("v = 2\n", encoding="utf-8")
    _git(upstream, "add", "web/index.ts", "server/mod.py")
    _git(upstream, "commit", "-m", "feat: update web and server")
    _git(upstream, "push", "origin", "main")
    expected_sha = _git(upstream, "rev-parse", "--short=7", "HEAD")

    monkeypatch.setattr(updates, "_find_npm_bin", lambda: "/usr/bin/npm")
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if cmd and cmd[0] == "/usr/bin/npm":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 1))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(updates.subprocess, "run", fake_run)

    res = updates.apply_remote_updates(repo_dir=local_repo, build_timeout=3.0)
    assert res["ok"] is True
    assert res["updated"] is True
    assert res["previous_sha"] == prev_sha
    assert res["current_sha"] == expected_sha
    assert res["web_changed"] is True
    assert res["web_rebuilt"] is False
    assert res["backend_changed"] is True
    assert res["restart_required"] is True
    assert "timed out" in (res["build_error"] or "").lower()
    assert _git(local_repo, "rev-parse", "--short=7", "HEAD") == expected_sha


def test_updates_http_endpoints(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from server import config
    from server.app import create_app

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "chatroom.db")
    monkeypatch.setattr(config, "ROOMS_DIR", tmp_path / "rooms")

    monkeypatch.setattr(
        updates,
        "get_local_updates",
        lambda limit=15: {
            "available": True,
            "current_sha": "c35d1ec",
            "branch": "main",
            "remote_ref": "origin/main",
            "installed": [],
            "error": None,
        },
    )
    monkeypatch.setattr(
        updates,
        "check_remote_updates",
        lambda limit=30: {
            "checked_at": "2026-12-21T13:45:00Z",
            "remote_ref": "origin/main",
            "remote_sha": "abc1234",
            "ahead_count": 1,
            "up_to_date": False,
            "can_apply": True,
            "apply_block_reason_en": None,
            "apply_block_reason_zh": None,
            "uninstalled": [],
            "error": None,
        },
    )
    monkeypatch.setattr(
        updates,
        "apply_remote_updates",
        lambda: {
            "ok": True,
            "updated": True,
            "up_to_date": False,
            "previous_sha": "c35d1ec",
            "current_sha": "abc1234",
            "branch": "main",
            "remote_ref": "origin/main",
            "commits_applied": 1,
            "web_changed": True,
            "web_rebuilt": True,
            "backend_changed": False,
            "deps_changed": False,
            "restart_required": False,
            "build_error": None,
            "error": None,
            "error_zh": None,
        },
    )

    with TestClient(create_app()) as tc:
        r1 = tc.get("/api/updates?limit=5")
        assert r1.status_code == 200
        assert r1.json()["current_sha"] == "c35d1ec"

        r2 = tc.post("/api/updates/check?limit=10")
        assert r2.status_code == 200
        assert r2.json()["ahead_count"] == 1
        assert r2.json()["up_to_date"] is False
        assert r2.json()["can_apply"] is True

        # Apply endpoint MUST reject unauthenticated / unconfigured / wrong password calls
        assert tc.post("/api/updates/apply", json={"auth": {"method": "password", "password": "pw"}}).status_code == 400
        assert tc.post("/api/auth/setup-password", json={"password": "test-secret-pw"}).status_code == 200
        assert tc.post("/api/updates/apply", json={"auth": {"method": "password", "password": "wrong"}}).status_code == 401

        r3 = tc.post("/api/updates/apply", json={"auth": {"method": "password", "password": "test-secret-pw"}})
        assert r3.status_code == 200
        body = r3.json()
        assert body["ok"] is True
        assert body["updated"] is True
        assert body["current_sha"] == "abc1234"
        assert body["verified_method"] == "password"
