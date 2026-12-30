"""Resume a verified Crosstalk reminder without injecting a second user turn."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable

_log = logging.getLogger(__name__)
AUTO_START_GRACE = 2


class _WriterBusy(Exception):
    pass


class _RpcError(Exception):
    pass


class _Session:
    def __init__(self, proc: asyncio.subprocess.Process, thread: str,
                 on_started: Callable[[_Session], None] | None = None):
        self.proc = proc
        self.thread = thread
        self.on_started = on_started
        self.turn = None
        self.completed = None
        self.request_id = 0
        self._interrupt_id: int | None = None
        self._interrupt_result: asyncio.Future[bool] | None = None

    async def interrupt(self, turn_id: str) -> bool:
        # resume() remains the only reader, even if turn/started arrived before
        # the response to thread/resume. An empty RPC result is NOT completion.
        if not turn_id or self.turn != turn_id or self.completed is not None:
            return False
        if self._interrupt_result is None or self._interrupt_result.done():
            self.request_id += 1
            self._interrupt_id = self.request_id
            self._interrupt_result = asyncio.get_running_loop().create_future()
            await self.send({"id": self._interrupt_id, "method": "turn/interrupt",
                             "params": {"threadId": self.thread, "turnId": turn_id}})
        return await asyncio.shield(self._interrupt_result)

    def _finish_interrupt(self, success: bool) -> None:
        if self._interrupt_result is not None and not self._interrupt_result.done():
            self._interrupt_result.set_result(success)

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
                    if self.on_started:
                        self.on_started(self)
                elif method == "turn/completed" and turn["id"] == self.turn:
                    self.completed = turn["status"]
                    self._finish_interrupt(self.completed == "interrupted")
        elif not method and message.get("id") == self._interrupt_id and "error" in message:
            self._finish_interrupt(False)
        return message

    async def call(self, method: str, **params) -> dict:
        self.request_id += 1
        request_id = self.request_id
        await self.send({"id": request_id, "method": method, "params": params})
        while True:
            msg = await self.receive()
            if "method" in msg or msg.get("id") != request_id:
                continue
            if "error" in msg:
                if "active writer" in msg["error"]["message"]:
                    raise _WriterBusy
                raise _RpcError(method)
            return msg["result"]

    async def _inspect(self, submission: str, notice: str, expected: str) -> str | None:
        reply = await self.call("thread/read", threadId=self.thread, includeTurns=False)
        thread = reply["thread"]
        if thread["id"] != self.thread or thread["status"]["type"] != expected:
            return "already loaded"
        queue = await self.call("thread/queue/list", threadId=self.thread, limit=2)
        if queue["nextCursor"] is not None or len(queue["data"]) > 1:
            return "mixed queue"
        if not queue["data"]:
            return "consumed"
        item = queue["data"][0]
        inputs = item["input"]
        if (item["id"] != submission or len(inputs) != 1
                or inputs[0]["type"] != "text" or inputs[0]["text"] != notice):
            return "receipt mismatch"
        return None

    async def _wait_started(self) -> None:
        while self.turn is None:
            await self.receive()

    async def resume(self, submission: str, notice: str, pending: Callable[[], bool]) -> str:
        async with asyncio.timeout(30):
            await self.call("initialize", clientInfo={"name": "crosstalk", "version": "0.1.0"},
                            capabilities={"experimentalApi": True})
            await self.send({"method": "initialized", "params": {}})
            # Resume itself can drain the queue. Never load mixed or edited input.
            skip = await self._inspect(submission, notice, "notLoaded")
            if skip:
                return skip
            if not await asyncio.to_thread(pending):
                return "no longer pending"
            # notLoaded is local to THIS server. Codex's writer lock arbitrates
            # with Desktop. Do not force a takeover or supply session overrides.
            await self.call("thread/resume", threadId=self.thread, excludeTurns=True)
            try:
                await asyncio.wait_for(self._wait_started(), timeout=AUTO_START_GRACE)
            except TimeoutError:
                # Interrupting the previous turn can leave a resumed thread idle
                # with input still queued. Re-read both status and receipt; a
                # turn/started notification can interleave with ANY response.
                skip = await self._inspect(submission, notice, "idle")
                if not self.turn and skip in ("mixed queue", "receipt mismatch"):
                    return skip
                if not self.turn and not skip:
                    if not await asyncio.to_thread(pending):
                        return "no longer pending"
                    if not self.turn:
                        try:
                            await self.call("thread/queue/start", threadId=self.thread,
                                            queuedSubmissionId=submission)
                        except _RpcError:
                            # Auto-drain may have won the race just before start.
                            # Wait for its event rather than closing its writer.
                            if not self.turn:
                                _log.info("Codex queue start declined for %s", self.thread)
                # A consumed receipt or an active thread can precede turn/started.
                await self._wait_started()

        # Stdio owns the resumed turn. Closing it on the resume response would
        # cut the turn short. Wait on events (not polling), then release the writer.
        while self.completed is None:
            await asyncio.wait_for(self.receive(), timeout=1800)
        return self.completed


async def resume_pending(binary: str, env: dict[str, str], thread: str, submission: str,
                         notice: str, pending: Callable[[], bool],
                         on_started: Callable[[_Session], None] | None = None) -> str:
    """Use a temporary local app-server even on Macs without a managed daemon."""
    proc = await asyncio.create_subprocess_exec(
        binary, "app-server", "--stdio", env=env, limit=8 * 1024 * 1024,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    session = _Session(proc, thread, on_started)
    try:
        return await session.resume(submission, notice, pending)
    except _WriterBusy:
        return "owned by another client"
    finally:
        session._finish_interrupt(False)
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.communicate(), timeout=5)
        except TimeoutError:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
