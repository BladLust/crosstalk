import json
from unittest.mock import Mock

import pytest

from tools import agent_msg as bridge
from tools.agent_msg_remote import transact


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    file = tmp_path / "mailbox"
    file.touch()
    path = tmp_path / "state.json"
    monkeypatch.setenv("AGENT_MSG_SSH_HOST", "gpuhost")
    monkeypatch.setenv("AGENT_MSG_REMOTE_PATH", "/srv/inbox.txt")
    monkeypatch.setattr(bridge, "remote", lambda **kw: transact({**kw, "label": bridge.label()}, file))
    calls = Mock()
    monkeypatch.setattr(bridge, "alarm", calls)
    monkeypatch.setenv("CODEX_THREAD_ID", "test-id")
    calls.side_effect = lambda op, *args: {
        "list": {"alarms": []}, "on": {"id": 7}, "trigger": {"matched": [7]},
    }[op]

    def cli(*args):
        return bridge.execute(path, bridge.parser().parse_args(args))

    cli("once")
    cli("arm", "--room", "Demo")
    return cli, file, calls, path


def test_status_is_read_only(tmp_path):
    path = tmp_path / "not-yet-started" / "state.json"
    assert bridge.execute(path, bridge.parser().parse_args(["status"])) == {}
    assert not path.parent.exists()


def test_touch_receipts_and_silent_restart(inbox, capsys):
    cli, file, calls, path = inbox
    file.touch()
    file.write_text("\n   \r\n")
    assert cli("once")["armed"] == 7
    file.write_text("  请腾一张卡  ")
    tick = cli("once")["job"]["ticket"]
    assert cli("once")["job"]["ticket"] == tick
    assert "请腾" not in path.read_text() and "请腾" not in str(calls.call_args_list)
    cli("read")
    assert json.loads(capsys.readouterr().out)["external_request"] == ["请腾一张卡"]
    cli("received", tick, "正在处理")
    assert cli("done", tick, "已完成")["armed"] == 7
    assert file.read_text().count("[agent:gpuhost:") == 2
    file.touch()
    assert cli("once")["armed"] == 7
    file.write_text("请腾一张卡\n\n")
    assert cli("once")["armed"] == 7
    assert sum(c.args[0] == "trigger" for c in calls.call_args_list) == 1


def test_concurrent_requests_not_consumed_by_receipts(inbox, capsys):
    cli, file, calls, _ = inbox
    file.write_text("one\n")
    first = cli("once")["job"]["ticket"]
    cli("read")
    capsys.readouterr()
    with file.open("a") as f:
        f.write("two\n")
    cli("received", first, "ok")
    with file.open("a") as f:
        f.write("three\n")
    assert cli("once")["job"]["phase"] == "received"
    cli("done", first, "finished")
    assert cli("once")["job"]["ticket"] != first
    cli("read")
    assert json.loads(capsys.readouterr().out)["external_request"] == ["two", "three"]
    assert len({c.args[-1] for c in calls.call_args_list if c.args[0] == "trigger"}) == 2


def test_receipt_order_and_owner(inbox):
    cli, file, _, _ = inbox
    file.write_text("message")
    tick = cli("once")["job"]["ticket"]
    for cmd in [("received", tick, "early"), ("done", tick, "early"),
                ("arm", "--room", "Demo"), ("read", "--id", "other")]:
        with pytest.raises(ValueError):
            cli(*cmd)
    cli("read")
    for cmd in [("received", "old", "invalid"), ("received", tick, "a\nb")]:
        with pytest.raises(ValueError):
            cli(*cmd)
    assert file.read_text() == "message"
    # The previous write succeeded but the SSH response never arrived.
    transact({"op": "received", "ticket": tick, "note": "received", "label": "gpuhost"}, file)
    cli("received", tick, "received")
    assert file.read_text().count(":received]") == 1


def test_uncertain_trigger_never_replays_and_rearm_is_recoverable(inbox):
    cli, file, calls, _ = inbox
    file.write_text("message")
    normal = calls.side_effect
    calls.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        cli("once")
    job = cli("once")["job"]
    assert job["phase"] == "uncertain"
    cli("read")
    cli("received", job["ticket"], "ok")
    with pytest.raises(TimeoutError):
        cli("done", job["ticket"], "finished")
    assert cli("status")["job"]["phase"] == "done"
    calls.side_effect = normal
    assert cli("arm", "--room", "Demo")["armed"] == 7
    assert cli("once")["armed"] == 7
    assert file.read_text().count(":done]") == 1


def test_host_and_path_come_from_local_config(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_MSG_SSH_HOST", raising=False)
    monkeypatch.delenv("AGENT_MSG_REMOTE_PATH", raising=False)
    monkeypatch.setattr(bridge, "CONFIG", tmp_path / "agent_msg.json")
    with pytest.raises(ValueError):
        bridge.settings()
    bridge.CONFIG.write_text(json.dumps({"ssh_host": "lab box", "remote_path": "/srv/inbox.txt"}))
    assert bridge.settings() == ("lab box", "/srv/inbox.txt")
    assert bridge.event() == "gpu.lab-box.agent-msg"
    assert bridge.state_path().name == "agent-msg-lab-box.json"
    monkeypatch.setenv("AGENT_MSG_SSH_HOST", "other")
    assert bridge.label() == "other"
