"""Bounded server->client queue. put_* never blocks and never awaits: the engine can not be stalled
by a slow socket. Policy (BUILD_PLAN S3): drop-oldest ONLY for captions; if audio or must-arrive
control/event messages exceed the bounds we set `overflowed` and the gateway closes the client with
CLOSE_SLOW (the client reconnects and resumes from its last seq; nothing durable is lost).
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Item:
    kind: str           # "audio" | "control" | "caption"
    data: Any           # bytes for audio, dict for control/caption


class Outbox:
    def __init__(self, *, max_bytes: int = 4 * 1024 * 1024, max_items: int = 2000, max_captions: int = 20):
        self._q: deque[Item] = deque()
        self._max_bytes, self._max_items, self._max_captions = max_bytes, max_items, max_captions
        self._bytes = 0
        self._captions = 0
        self._ready = asyncio.Event()
        self.overflow_event = asyncio.Event()

    @property
    def overflowed(self) -> bool:
        return self.overflow_event.is_set()

    def __len__(self) -> int:
        return len(self._q)

    def _push(self, item: Item) -> None:
        self._q.append(item)
        if item.kind == "audio":
            self._bytes += len(item.data)
        self._ready.set()
        if self._bytes > self._max_bytes or len(self._q) > self._max_items:
            self.overflow_event.set()

    def put_audio(self, pcm: bytes) -> None:
        self._push(Item("audio", pcm))

    def put_control(self, msg: dict) -> None:
        self._push(Item("control", msg))

    def put_caption(self, msg: dict) -> None:
        self._push(Item("caption", msg))
        self._captions += 1
        while self._captions > self._max_captions:
            for i, it in enumerate(self._q):          # oldest CAPTION only, never audio/control
                if it.kind == "caption":
                    del self._q[i]
                    self._captions -= 1
                    break

    def flush_audio(self) -> None:
        """Barge-in / epoch bump: queued agent audio is stale. Everything else stays in order."""
        self._q = deque(it for it in self._q if it.kind != "audio")
        self._bytes = 0

    def pop_nowait(self) -> Item | None:
        if not self._q:
            self._ready.clear()
            return None
        it = self._q.popleft()
        if it.kind == "audio":
            self._bytes -= len(it.data)
        elif it.kind == "caption":
            self._captions -= 1
        return it

    async def pop(self) -> Item:
        while True:
            it = self.pop_nowait()
            if it is not None:
                return it
            await self._ready.wait()
