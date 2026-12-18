"""One-shot Codex stdio app-server client. No queue mutation or manual turn/start."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

_log = logging.getLogger(__name__)


class _WriterBusy(Exception):
    pass


class _Session:
    def __init__(self, proc: asyncio.subprocess.Process, thread: str):
        self.proc = proc
        self.thread = thread
        self.turn = None
        self.completed = None
        self.request_id = 0

    async def send(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message).encode() + b"\n")
        await self.proc.stdin.drain()

    async def receive(self) -> dict:
        line = await self.proc.stdout.readline()
        if not line:
            raise EOFError
        message = json.loads(line)
        method = message.get("method")
        if method and "id" in message:
            # This is not an interactive client. It must never grant approvals.
            await self.send({"id": message["id"], "error": {
                "code": -32601, "message": "No interactive client available",
            }})
            _log.warning("Codex wake: client interaction unavailable for %s", self.thread)
        elif method in ("turn/started", "turn/completed"):
            params = message["params"]
            if params["threadId"] == self.thread:
                turn = params["turn"]
                if method == "turn/started" and self.turn is None:
                    self.turn = turn["id"]
                elif method == "turn/completed" and turn["id"] == self.turn:
                    self.completed = turn["status"]
        return message

    async def call(self, method: str, **params) -> dict:
        self.request_id += 1
        await self.send({"id": self.request_id, "method": method, "params": params})
        while True:
            msg = await self.receive()
            if "method" in msg or msg.get("id") != self.request_id:
                continue
            if "error" in msg:
                if "active writer" in msg["error"]["message"]:
                    raise _WriterBusy
                raise RuntimeError(method)
            return msg["result"]

    async def resume(self, submission: str, notice: str, pending: Callable[[], bool]) -> str:
        async with asyncio.timeout(30):
            await self.call("initialize", clientInfo={"name": "crosstalk", "version": "0.1.0"},
                            capabilities={"experimentalApi": True})
            await self.send({"method": "initialized", "params": {}})
            reply = await self.call("thread/read", threadId=self.thread, includeTurns=False)
            thread = reply["thread"]
            if thread["id"] != self.thread or thread["status"]["type"] != "notLoaded":
                return "already loaded"
            # A resume can drain more than one item: don't wake unrelated user input.
            queue = await self.call("thread/queue/list", threadId=self.thread, limit=2)
            if queue["nextCursor"] is not None or len(queue["data"]) != 1:
                return "consumed or mixed queue"
            item = queue["data"][0]
            inputs = item["input"]
            if (item["id"] != submission or len(inputs) != 1
                    or inputs[0]["type"] != "text" or inputs[0]["text"] != notice):
                return "receipt mismatch"
            if not await asyncio.to_thread(pending):
                return "no longer pending"
            # notLoaded is local to THIS server. Codex's writer lock arbitrates
            # with Desktop. Do not force a takeover or supply session overrides.
            await self.call("thread/resume", threadId=self.thread, excludeTurns=True)
            while self.turn is None:
                await self.receive()

        # Stdio owns the resumed turn. Closing it on the resume response would
        # cut the turn short. Wait on events (not polling), then release the writer.
        while self.completed is None:
            await asyncio.wait_for(self.receive(), timeout=1800)
        return self.completed


async def resume_pending(binary: str, env: dict[str, str], thread: str, submission: str,
                         notice: str, pending: Callable[[], bool]) -> str:
    """Use a temporary local app-server even on Macs without a managed daemon."""
    proc = await asyncio.create_subprocess_exec(
        binary, "app-server", "--stdio", env=env, limit=8 * 1024 * 1024,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        return await _Session(proc, thread).resume(submission, notice, pending)
    except _WriterBusy:
        return "owned by another client"
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.communicate(), timeout=5)
        except TimeoutError:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
