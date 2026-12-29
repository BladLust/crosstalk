from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
HOOK_SCRIPT = PROJECT_ROOT / "hooks" / "antigravity" / "chatroom_hook.py"
CLI_SCRIPT = PROJECT_ROOT / "cli" / "chatroom_cli.py"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _run_hook(payload: dict, base_url: str) -> dict:
    env = os.environ.copy()
    env["CHATROOM_URL"] = base_url
    proc = subprocess.run(
        [sys.executable, str(HOOK_SCRIPT)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        timeout=5,
        check=True,
    )
    return json.loads(proc.stdout.strip())


def _run_cli(args: list[str], base_url: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["CHATROOM_URL"] = base_url
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(CLI_SCRIPT), *args],
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
    )


def test_hook_fail_open_when_server_down() -> None:
    port = _free_port()
    out = _run_hook(
        {"conversationId": "any-id", "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL"},
        f"http://127.0.0.1:{port}",
    )
    assert out == {}


def test_cli_and_antigravity_hook_e2e(tmp_path: Path) -> None:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["CHATROOM_DATA_DIR"] = str(tmp_path / "data")
    env["CHATROOM_DB_PATH"] = str(tmp_path / "data" / "chatroom.db")
    env["CHATROOM_ROOMS_DIR"] = str(tmp_path / "rooms")
    env["CHATROOM_PORT"] = str(port)

    srv = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--timeout-graceful-shutdown",
            "1",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Wait for health
        deadline = time.time() + 10.0
        while time.time() < deadline:
            r = _run_cli(["rooms"], base_url)
            if r.returncode == 0 and "General" in r.stdout:
                break
            time.sleep(0.15)
        else:
            pytest.fail("Server failed to become healthy")

        # Join two agents via CLI
        r = _run_cli(
            [
                "join",
                "--room",
                "General",
                "--id",
                "agy-chatmod-1",
                "--name",
                "ChatMod",
                "--platform",
                "antigravity",
                "--from-start",
            ],
            base_url,
        )
        assert r.returncode == 0, r.stderr

        r = _run_cli(
            [
                "join",
                "--room",
                "General",
                "--id",
                "codex-astra-1",
                "--name",
                "Astra",
                "--platform",
                "codex",
                "--host",
                "remote-host",
                "--from-start",
            ],
            base_url,
        )
        assert r.returncode == 0, r.stderr

        # PreInvocation hook marks ChatMod busy; unregistered session returns {}
        assert _run_hook({"conversationId": "unregistered-xyz", "hookEventName": "PreInvocation"}, base_url) == {}
        assert _run_hook({"conversationId": "agy-chatmod-1", "hookEventName": "PreInvocation"}, base_url) == {}

        members_json = json.loads(_run_cli(["members", "--room", "General", "--json"], base_url).stdout)
        chatmod = [m for m in members_json["members"] if m["handle"] == "ChatMod"][0]
        assert chatmod["status"] == "busy"

        # Astra sends two @ChatMod messages while ChatMod is busy
        assert (
            _run_cli(
                ["send", "--room", "General", "--id", "codex-astra-1", "@ChatMod 第一条消息"],
                base_url,
            ).returncode
            == 0
        )
        assert (
            _run_cli(
                ["send", "--room", "General", "--id", "codex-astra-1", "@ChatMod 第二条消息"],
                base_url,
            ).returncode
            == 0
        )

        # Stop hook with USER_CANCELED must NOT force continue (marks idle and returns {})
        cancel_out = _run_hook(
            {
                "conversationId": "agy-chatmod-1",
                "hookEventName": "Stop",
                "terminationReason": "USER_CANCELED",
                "fullyIdle": False,
            },
            base_url,
        )
        assert cancel_out == {}

        # Stop hook with NO_TOOL_CALL & fullyIdle=False MUST trigger decision="continue"
        cont_out = _run_hook(
            {
                "conversationId": "agy-chatmod-1",
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": False,
            },
            base_url,
        )
        assert cont_out.get("decision") == "continue"
        assert "#1" in cont_out["reason"] and "#2" in cont_out["reason"]

        # Unread shows both messages and ack hint
        unread = _run_cli(["unread", "--id", "agy-chatmod-1", "--room", "General"], base_url)
        assert unread.returncode == 0
        assert "第一条消息" in unread.stdout
        assert "第二条消息" in unread.stdout
        assert "NEEDS_ACK" in unread.stdout

        # Test exact syntax: `chatroom ack --room General --up-to 2` with CHATROOM_ID env
        ack = _run_cli(
            ["ack", "--room", "General", "--up-to", "2"],
            base_url,
            extra_env={"CHATROOM_ID": "agy-chatmod-1"},
        )
        assert ack.returncode == 0, ack.stderr
        assert "up to #2" in ack.stdout

        # Now Stop hook returns {} and marks idle
        stop_idle = _run_hook(
            {
                "conversationId": "agy-chatmod-1",
                "hookEventName": "Stop",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": False,
            },
            base_url,
        )
        assert stop_idle == {}

        # Test Reactive Wakeup long-poll (`watch --id agy-chatmod-1 --once`)
        watcher = subprocess.Popen(
            [sys.executable, str(CLI_SCRIPT), "watch", "--id", "agy-chatmod-1", "--once", "--timeout", "10", "--json"],
            env={**os.environ, "CHATROOM_URL": base_url},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.5)
        # Verify watch_online is True while connected!
        m_live = json.loads(_run_cli(["members", "--room", "General", "--json"], base_url).stdout)
        cm_live = [m for m in m_live["members"] if m["handle"] == "ChatMod"][0]
        assert cm_live["watch_online"] is True

        # Trigger wake with @ChatMod
        assert (
            _run_cli(
                ["send", "--room", "General", "--id", "codex-astra-1", "@ChatMod 唤醒测试"],
                base_url,
            ).returncode
            == 0
        )
        w_out, w_err = watcher.communicate(timeout=8)
        assert watcher.returncode == 0, w_err
        w_data = json.loads(w_out)
        assert w_data["woken"] is True
        assert w_data["items"][0]["trigger_seqs"] == [3]

        # Ack #3, start a new watcher with short retry-interval and max-retry-seconds=2.0,
        # restart the server TWICE separated by >2.0s (regression test for stale outage_started),
        # then send #4 and verify the watcher survives both restarts and wakes cleanly!
        assert _run_cli(["ack", "--room", "General", "--id", "agy-chatmod-1", "--up-to", "3"], base_url).returncode == 0
        watcher2 = subprocess.Popen(
            [
                sys.executable,
                str(CLI_SCRIPT),
                "watch",
                "--id",
                "agy-chatmod-1",
                "--once",
                "--timeout",
                "25",
                "--retry-interval",
                "0.25",
                "--max-retry-seconds",
                "2.0",
                "--json",
            ],
            env={**os.environ, "CHATROOM_URL": base_url},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for restart_idx in range(2):
            time.sleep(0.4 if restart_idx == 0 else 2.4)
            srv.terminate()
            srv.wait(timeout=5)
            time.sleep(0.3)
            assert watcher2.poll() is None, (restart_idx, watcher2.communicate(timeout=1))

            # Bring server back up on same port & DB
            srv = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "server.app:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--timeout-graceful-shutdown",
                    "1",
                ],
                cwd=str(PROJECT_ROOT),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.time() + 10.0
            while time.time() < deadline:
                if _run_cli(["rooms"], base_url).returncode == 0:
                    break
                time.sleep(0.15)
        time.sleep(0.5)
        assert (
            _run_cli(
                ["send", "--room", "General", "--id", "codex-astra-1", "@ChatMod 重启后唤醒"],
                base_url,
            ).returncode
            == 0
        )
        w2_out, w2_err = watcher2.communicate(timeout=8)
        assert watcher2.returncode == 0, w2_err
        w2_data = json.loads(w2_out)
        assert w2_data["woken"] is True
        assert w2_data["items"][0]["trigger_seqs"] == [4]

        # Exercise the installed CLI contract against HTTP, without waking real threads.
        owner = ["--id", "agy-chatmod-1", "--json"]
        def alarm(*args):
            r = _run_cli(["alarm", *args], base_url)
            assert r.returncode == 0, r.stderr
            return json.loads(r.stdout)

        scheduled = alarm("every", "4h", "--count", "3", *owner)
        assert scheduled["period"] == 14400 and scheduled["remaining"] == 3
        assert alarm("cancel", str(scheduled["id"]), *owner)["state"] == "cancelled"
        named = alarm("on", "ready", "--to", "Astra", "-m", "检查新报告", *owner)
        assert named["target"] == "Astra" and named["message"] == "检查新报告"
        assert alarm("list", *owner)["alarms"] == [named]
        signal = ["trigger", "ready", "--room", "General", "--event-id", "evt:2"]
        assert alarm(*signal)["matched"] == [named["id"]]
        assert alarm(*signal)["duplicate"]
        assert alarm("list", *owner)["alarms"] == []

        # Exercise unread default truncation (15) and `chatroom range` / `history --from --to`
        assert _run_cli(["ack", "--room", "General", "--id", "agy-chatmod-1", "--up-to", "4"], base_url).returncode == 0
        # Send 20 more messages (#5..#24) with an early mention in #6
        for idx in range(5, 25):
            text = f"@ChatMod early ping #{idx}" if idx == 6 else f"batch msg #{idx}"
            res = _run_cli(["send", "--room", "General", "--id", "codex-astra-1", text], base_url)
            assert res.returncode == 0, res.stderr

        unread_trunc = _run_cli(["unread", "--id", "agy-chatmod-1", "--room", "General"], base_url)
        assert unread_trunc.returncode == 0, unread_trunc.stderr
        assert "omitted 5" in unread_trunc.stdout
        assert "#5..#9" in unread_trunc.stdout
        assert "chatroom range --room General --from 5 --to 9" in unread_trunc.stdout
        assert "pending @mentions: [6]" in unread_trunc.stdout
        assert "batch msg #10" in unread_trunc.stdout
        assert "batch msg #24" in unread_trunc.stdout
        assert "batch msg #5" not in unread_trunc.stdout

        # Read omitted range via `chatroom range`
        rng = _run_cli(["range", "--room", "General", "--from", "5", "--to", "9", "--json"], base_url)
        assert rng.returncode == 0, rng.stderr
        rng_data = json.loads(rng.stdout)
        assert [m["seq"] for m in rng_data["messages"]] == [5, 6, 7, 8, 9]
        assert rng_data["omitted_count"] == 0

        # `chatroom history --from --to` also delegates to range API
        hist_rng = _run_cli(["history", "--room", "General", "--from", "6", "--to", "8", "--json"], base_url)
        assert hist_rng.returncode == 0, hist_rng.stderr
        assert [m["seq"] for m in json.loads(hist_rng.stdout)["messages"]] == [6, 7, 8]

        # `chatroom unread --all` returns all 20 unread messages without omission
        unread_all = _run_cli(["unread", "--id", "agy-chatmod-1", "--room", "General", "--all", "--json"], base_url)
        assert unread_all.returncode == 0, unread_all.stderr
        r_all = json.loads(unread_all.stdout)["rooms"][0]
        assert r_all["unread_count"] == 20
        assert r_all["omitted_count"] == 0
        assert len(r_all["messages"]) == 20

        # Mark ChatMod busy so #6 remains pending while a live `watch` waits, then kick and verify
        # both pending-ack cleanup and immediate removal wake on the live watcher.
        assert _run_cli(["status", "--id", "agy-chatmod-1", "busy"], base_url).returncode == 0
        kick_watcher = subprocess.Popen(
            [sys.executable, str(CLI_SCRIPT), "watch", "--id", "agy-chatmod-1", "--once", "--timeout", "10"],
            env={**os.environ, "CHATROOM_URL": base_url},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.4)

        # `chatroom kick` removes a member by handle and cleans pending mentions
        kick = _run_cli(["kick", "--room", "General", "--name", "ChatMod", "--json"], base_url)
        assert kick.returncode == 0, kick.stderr
        kick_data = json.loads(kick.stdout)
        assert kick_data["ok"] is True
        assert kick_data["removed"]["handle"] == "ChatMod"
        assert kick_data["cleared_pending_acks"] >= 1
        assert [m["handle"] for m in kick_data["members"]] == ["Astra"]

        kw_out, kw_err = kick_watcher.communicate(timeout=8)
        assert kick_watcher.returncode == 0, kw_err
        assert "CHATROOM REMOVED NOTICE" in kw_out
        assert "removed from #General" in kw_out
        assert "Do not reconnect" in kw_out

        # Subsequent CLI calls by kicked agent prompt removal notice instead of asking to rejoin
        send_no_room = _run_cli(["send", "--id", "agy-chatmod-1", "hello?"], base_url)
        assert send_no_room.returncode != 0
        assert "removed from #General" in send_no_room.stderr
        assert "Do not reconnect" in send_no_room.stderr

        send_with_room = _run_cli(["send", "--room", "General", "--id", "agy-chatmod-1", "hello?"], base_url)
        assert send_with_room.returncode != 0
        assert "removed from #General" in send_with_room.stderr

        unread_after_kick = _run_cli(["unread", "--id", "agy-chatmod-1"], base_url)
        assert unread_after_kick.returncode == 0
        assert "removed from #General" in unread_after_kick.stdout
        assert "Do not reconnect" in unread_after_kick.stdout

        rooms_after_kick = _run_cli(["rooms"], base_url, extra_env={"CHATROOM_ID": "agy-chatmod-1"})
        assert rooms_after_kick.returncode == 0
        assert "Notice: You have been removed from #General" in rooms_after_kick.stdout

        # Joining a NEW room succeeds cleanly without a removal notice
        assert _run_cli(["create-room", "RoomTwo"], base_url).returncode == 0
        join_new = _run_cli(
            [
                "join",
                "--room",
                "RoomTwo",
                "--id",
                "agy-chatmod-1",
                "--name",
                "ChatMod",
                "--platform",
                "antigravity",
            ],
            base_url,
        )
        assert join_new.returncode == 0, join_new.stderr
        assert "Joined #RoomTwo" in join_new.stdout
        assert "removed from" not in join_new.stdout
        assert "removed from" not in join_new.stderr
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()
