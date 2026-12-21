from __future__ import annotations

import asyncio
import json
import threading
from collections import defaultdict
from typing import Any


class EventBroker:
    def __init__(self) -> None:
        self._state_lock = threading.RLock()
        self._sse_queues: set[asyncio.Queue[str | None]] = set()
        self._agent_waiters: dict[str, set[asyncio.Event]] = defaultdict(set)
        self.shutting_down: bool = False

    @property
    def state_lock(self) -> threading.RLock:
        return self._state_lock

    def reset_shutdown(self) -> None:
        self.shutting_down = False

    def begin_shutdown(self) -> None:
        self.shutting_down = True
        with self._state_lock:
            waiter_lists = [list(w) for w in self._agent_waiters.values()]
            queues = list(self._sse_queues)
        for waiters in waiter_lists:
            for ev in waiters:
                ev.set()
        for q in queues:
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass

    def subscribe_sse(self) -> asyncio.Queue[str | None]:
        q: asyncio.Queue[str | None] = asyncio.Queue(maxsize=256)
        with self._state_lock:
            self._sse_queues.add(q)
        return q

    def unsubscribe_sse(self, q: asyncio.Queue[str | None]) -> None:
        with self._state_lock:
            self._sse_queues.discard(q)

    def publish_sse(self, event_type: str, payload: dict[str, Any]) -> None:
        data = f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        with self._state_lock:
            dead: list[asyncio.Queue[str | None]] = []
            for q in list(self._sse_queues):
                try:
                    q.put_nowait(data)
                except asyncio.QueueFull:
                    dead.append(q)
            for q in dead:
                self._sse_queues.discard(q)

    def register_agent_waiter(self, conv_id: str) -> asyncio.Event:
        ev = asyncio.Event()
        with self._state_lock:
            was_online = bool(self._agent_waiters.get(conv_id))
            self._agent_waiters[conv_id].add(ev)
            if not was_online:
                self.publish_sse("watch_state", {"conv_id": conv_id, "watch_online": True})
        return ev

    def unregister_agent_waiter(self, conv_id: str, ev: asyncio.Event) -> None:
        with self._state_lock:
            waiters = self._agent_waiters.get(conv_id)
            if waiters:
                waiters.discard(ev)
                if not waiters:
                    self._agent_waiters.pop(conv_id, None)
                    self.publish_sse("watch_state", {"conv_id": conv_id, "watch_online": False})

    def is_agent_watch_online(self, conv_id: str) -> bool:
        with self._state_lock:
            return bool(self._agent_waiters.get(conv_id))

    def current_agent_waiters(self, conv_id: str) -> frozenset[asyncio.Event]:
        """Snapshot of live connections: a subsequent reconnect is not a recipient."""
        with self._state_lock:
            return frozenset(self._agent_waiters.get(conv_id, ()))

    def notify_agent(self, conv_id: str) -> None:
        with self._state_lock:
            waiters = list(self._agent_waiters.get(conv_id, ()))
        for ev in waiters:
            ev.set()


broker = EventBroker()
