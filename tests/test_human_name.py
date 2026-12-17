import json
import subprocess
import sys


def _name(tmp_path, env_name=None, settings=None):
    """Load server.config in a fresh interpreter, so the module-level handle is recomputed."""
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    if settings is not None:
        (data / "settings.json").write_text(settings, encoding="utf-8")
    env = {"CHATROOM_DATA_DIR": str(data), "PATH": "/usr/bin:/bin"}
    if env_name is not None:
        env["CHATROOM_HUMAN_NAME"] = env_name
    code = "from server import config, auth; print(config.HUMAN_HANDLE); print(auth.HUMAN_USER_ID.decode())"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    return out.stdout.split()


def test_default_is_neutral(tmp_path):
    assert _name(tmp_path) == ["Human", "agent-chatroom-human-v1"]


def test_settings_file_then_env_override(tmp_path):
    assert _name(tmp_path, settings=json.dumps({"human_name": "Alice"}))[0] == "Alice"
    assert _name(tmp_path, env_name="Bob", settings=json.dumps({"human_name": "Alice"}))[0] == "Bob"


def test_bad_settings_fall_back(tmp_path):
    assert _name(tmp_path, settings="not json")[0] == "Human"
    assert _name(tmp_path, settings="[]")[0] == "Human"
