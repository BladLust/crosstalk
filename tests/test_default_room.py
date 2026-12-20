import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import config, db
from server.app import create_app


def _default_room(tmp_path, env_room=None, settings=None):
    """Load server.config in a fresh interpreter so module-level defaults are recomputed."""
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    if settings is not None:
        (data / "settings.json").write_text(settings, encoding="utf-8")
    env = {"CHATROOM_DATA_DIR": str(data), "PATH": "/usr/bin:/bin"}
    if env_room is not None:
        env["CHATROOM_DEFAULT_ROOM"] = env_room
    code = (
        "from server import config; "
        "print(config.DEFAULT_ROOM_SLUG); "
        "print(config.DEFAULT_ROOM_TITLE); "
        "print(config.DEFAULT_ROOM_DESC)"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    return out.stdout.splitlines()


def test_default_room_is_neutral(tmp_path):
    assert _default_room(tmp_path) == ["General", "General", "General 协作聊天室"]


def test_default_room_settings_then_env_override(tmp_path):
    assert _default_room(tmp_path, settings=json.dumps({"default_room": "ExampleRoom"}))[0] == "ExampleRoom"
    assert (
        _default_room(tmp_path, env_room="MyProject", settings=json.dumps({"default_room": "ExampleRoom"}))[0]
        == "MyProject"
    )


def test_default_room_invalid_or_bad_settings_fall_back(tmp_path):
    for raw in (
        "not json",
        "[]",
        json.dumps({"default_room": None}),
        json.dumps({"default_room": 123}),
        json.dumps({"default_room": ""}),
        json.dumps({"default_room": "../escape"}),
        json.dumps({"default_room": "bad slug"}),
        json.dumps({"default_room": "-leading-dash"}),
    ):
        assert _default_room(tmp_path, settings=raw)[0] == "General"

    # Invalid env override must not fall through to settings.json or traverse paths
    assert (
        _default_room(tmp_path, env_room="../escape", settings=json.dumps({"default_room": "ValidRoom"}))[0]
        == "General"
    )


def _patch_paths(tmp_path: Path, monkeypatch, default_room: str) -> None:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "data" / "chatroom.db")
    monkeypatch.setattr(config, "ROOMS_DIR", tmp_path / "rooms")
    monkeypatch.setattr(config, "DEFAULT_ROOM_SLUG", default_room)
    monkeypatch.setattr(config, "DEFAULT_ROOM_TITLE", default_room)
    monkeypatch.setattr(config, "DEFAULT_ROOM_DESC", f"{default_room} 协作聊天室")


def test_custom_default_room_seeds_db_workspace_and_api(tmp_path: Path, monkeypatch):
    _patch_paths(tmp_path, monkeypatch, "ExampleRoom")
    with TestClient(create_app()) as client:
        rooms = client.get("/api/rooms").json()["rooms"]
        assert [r["slug"] for r in rooms] == ["ExampleRoom"]

        collab = Path(rooms[0]["collab_dir"])
        assert collab == (tmp_path / "rooms" / "ExampleRoom")
        assert (collab / "media").is_dir()
        assert (collab / "files").is_dir()
        assert (collab / "RULE.md").is_file()

        health = client.get("/api/health").json()
        assert health["default_room"] == rooms[0]["slug"] == "ExampleRoom"
        assert client.get(f"/api/rooms/{health['default_room']}").status_code == 200


@pytest.mark.parametrize(
    ("initial_slug", "restarted_config_slug"),
    [
        ("RLGrasp", "General"),       # upgrade from legacy HEAD database
        ("ExampleRoom", "MyProject"), # post-init config change + restart
    ],
)
def test_existing_db_restart_keeps_earliest_room_for_health_and_web(
    tmp_path: Path, monkeypatch, initial_slug: str, restarted_config_slug: str
):
    _patch_paths(tmp_path, monkeypatch, initial_slug)
    db.init_db()

    # Restart with a different initial-room config: existing DB is untouched.
    _patch_paths(tmp_path, monkeypatch, restarted_config_slug)
    with TestClient(create_app()) as client:
        rooms = client.get("/api/rooms").json()["rooms"]
        assert [r["slug"] for r in rooms] == [initial_slug]
        assert not (tmp_path / "rooms" / restarted_config_slug).exists()

        health = client.get("/api/health").json()
        assert health["default_room"] == rooms[0]["slug"] == initial_slug
        assert client.get(f"/api/rooms/{health['default_room']}").status_code == 200

        # Even if a second room matching the new config is later created, both
        # /api/health.default_room and Web's rooms[0] stay aligned on the earliest room.
        assert client.post("/api/rooms", json={"slug": restarted_config_slug}).status_code == 200
        rooms_after = client.get("/api/rooms").json()["rooms"]
        assert [r["slug"] for r in rooms_after] == [initial_slug, restarted_config_slug]
        assert client.get("/api/health").json()["default_room"] == rooms_after[0]["slug"] == initial_slug
