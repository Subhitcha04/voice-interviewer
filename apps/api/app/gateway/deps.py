"""Gateway wiring objects: dependencies, the audio sink and the event-broadcasting store wrapper."""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.engine.ports import LlmTurnPort, Store
from app.gateway.adapters import AudioSink, RealClock, Voice
from app.gateway.backends import SessionBackend
from app.gateway.outbox import Outbox
from app.observability import METRICS

if TYPE_CHECKING:
    from app.gateway.ws import Connection

_STATE_BY_EVENT = {
    "AI_RESPONSE_STARTED": "speaking", "AI_RESPONSE_COMPLETED": "listening", "INTERRUPTED": "listening",
    "SESSION_PAUSED": "paused", "SESSION_COMPLETED": "completed",
}


@dataclass
class GatewayDeps:
    backend: SessionBackend
    voice_factory: Callable[[str], Voice]
    llm: LlmTurnPort
    secret: bytes
    owner: str = "web-0"
    clock_factory: Callable[[], RealClock] = RealClock
    lease_ttl_s: float = 15.0
    lease_renew_s: float = 5.0
    hold_s: float = 60.0                  # Scenario D: keep the lease this long after a disconnect
    idle_timeout_s: float = 15.0          # Scenario D: no frame of any kind for this long = lost
    handshake_timeout_s: float = 10.0
    teardown_timeout_s: float = 5.0
    outbox_max_bytes: int = 4 * 1024 * 1024
    outbox_max_items: int = 2000
    outbox_max_captions: int = 20
    inbound_max_frames: int = 256
    now: Callable[[], float] = time.time
    on_completed: Callable[[str], Awaitable[None]] | None = None   # called once when an interview completes (enqueue evaluation)
    registry: dict[str, "Connection"] = field(default_factory=dict)


class _Sink:
    def __init__(self, outbox: Outbox):
        self.o = outbox
        self.epoch = 0

    def on_audio(self, pcm: bytes) -> None:
        self.o.put_audio(pcm)

    def on_flush(self) -> None:
        self.o.flush_audio()
        self.o.put_control({"type": "playback_flush", "generation_epoch": self.epoch})


class _BroadcastStore:
    """Wraps the fenced store: after a SUCCESSFUL append the event goes to the client. A fenced
    (StaleLease) append raises before this point, so a zombie never talks to the client either."""

    def __init__(self, inner: Store, outbox: Outbox, sink: _Sink, sid: str):
        self._inner, self._o, self._sink, self._sid = inner, outbox, sink, sid
        self._commit_at: float | None = None

    async def append(self, *, type, payload, generation_epoch, state_update=None) -> int:
        t0 = time.monotonic()
        seq = await self._inner.append(type=type, payload=payload, generation_epoch=generation_epoch,
                                       state_update=state_update)
        now = time.monotonic()
        METRICS.observe("vi_event_append_seconds", now - t0)
        METRICS.inc("vi_events_total", type=type)
        if type == "ANSWER_COMMITTED":
            self._commit_at = now
        elif type == "AI_RESPONSE_STARTED" and self._commit_at is not None:      # responsiveness: commit -> agent speaks
            METRICS.observe("vi_turn_latency_seconds", now - self._commit_at)
            self._commit_at = None
        elif type == "INTERRUPTED":
            METRICS.inc("vi_barge_in_total")
        self._sink.epoch = generation_epoch
        self._o.put_control({"type": "event", "event": _wire(self._sid, seq, type, payload, generation_epoch)})
        if type in _STATE_BY_EVENT:
            self._o.put_control({"type": "agent_state", "state": _STATE_BY_EVENT[type],
                                 "generation_epoch": generation_epoch})
        if type == "AI_RESPONSE_STARTED":
            self._o.put_caption({"type": "caption", "role": "agent", "text": payload.get("text", ""),
                                 "utterance_id": payload.get("utterance_id"), "seq": seq})
        elif type == "TRANSCRIPT_FINAL" and payload.get("text"):
            self._o.put_caption({"type": "caption", "role": "candidate", "text": payload["text"], "seq": seq})
        return seq

    async def events_after(self, after_seq: int):
        return await self._inner.events_after(after_seq)


def _wire(sid: str, seq: int, type_: str, payload: dict, gen: int) -> dict[str, Any]:
    return {"session_id": sid, "seq": seq, "type": type_, "payload": payload, "generation_epoch": gen}
