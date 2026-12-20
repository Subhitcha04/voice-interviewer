"""In-memory, virtual-clock doubles for the S2 runner acceptance tests (tests/test_runner.py).

They implement the ports in app/engine/ports.py without any socket, LLM or Postgres, and
without ever sleeping: a shared VirtualClock is advanced by the STT/TTS/LLM fakes as they
answer, so a scripted interview runs in microseconds and is fully deterministic.

The fakes mirror the MEASURED provider contract (docs/PROVIDER_FACTS.md): STT yields finals
only (no partials, no `processing`), with our-audio-clock timestamps.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.engine.models import TurnJudgment
from app.engine.ports import SttEvent, SttFinal, SttSpeechStart, SttUnavailable
from app.persistence.event_store import StaleLease


class VirtualClock:
    def __init__(self, start_ms: float = 0.0):
        self._now = float(start_ms)

    def now_ms(self) -> float:
        return self._now

    def advance_to(self, t_ms: float) -> None:
        if t_ms > self._now:
            self._now = float(t_ms)


DROP = object()  # sentinel in an STT script: an unrecoverable drop at that time


class FakeStt:
    """Scripted STT timeline. `script` is (at_ms, event) pairs in non-decreasing time order;
    `event` is an SttSpeechStart/SttFinal, or DROP to raise SttUnavailable at that moment."""

    def __init__(self, clock: VirtualClock, script: list[tuple[float, Any]] | None = None):
        self.clock = clock
        self._script = list(script or [])
        self._i = 0
        self.commits = 0

    def speech_start(self, at_ms: float) -> "FakeStt":
        self._script.append((at_ms, SttSpeechStart(at_ms)))
        return self

    def final(self, at_ms: float, text: str, start_ms: float | None = None) -> "FakeStt":
        self._script.append((at_ms, SttFinal(text, start_ms if start_ms is not None else at_ms, at_ms)))
        return self

    def drop(self, at_ms: float) -> "FakeStt":
        self._script.append((at_ms, DROP))
        return self

    async def next_within(self, deadline_ms: float) -> SttEvent | None:
        if self._i < len(self._script):
            at, ev = self._script[self._i]
            if at <= deadline_ms + 1e-6:
                self._i += 1
                self.clock.advance_to(at)
                if ev is DROP:
                    raise SttUnavailable("scripted drop")
                return ev
        self.clock.advance_to(deadline_ms)
        return None

    async def commit(self) -> None:
        self.commits += 1


@dataclass
class _Handle:
    durations_ms: list[int]
    total_ms: int
    cancelled: bool = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeTts:
    """Durations are deterministic (ms_per_char), or taken from `fixed` (one list per speak)."""

    def __init__(self, *, ms_per_char: int = 40, min_ms: int = 300, fixed: list[list[int]] | None = None):
        self.ms_per_char = ms_per_char
        self.min_ms = min_ms
        self._fixed = list(fixed or [])
        self.spoken: list[list[str]] = []
        self.handles: list[_Handle] = []

    async def speak(self, sentences: list[str]) -> _Handle:
        self.spoken.append(list(sentences))
        if self._fixed:
            durations = self._fixed.pop(0)
        else:
            durations = [max(self.min_ms, len(s) * self.ms_per_char) for s in sentences]
        h = _Handle(durations_ms=list(durations), total_ms=sum(durations))
        self.handles.append(h)
        return h

    @property
    def cancels(self) -> int:
        return sum(1 for h in self.handles if h.cancelled)


@dataclass
class LlmTurn:
    judgment: TurnJudgment | None  # None => invalid output / failure
    latency_ms: float = 0.0


class FakeLlm:
    def __init__(self, clock: VirtualClock, turns: list[LlmTurn] | None = None):
        self.clock = clock
        self._turns = list(turns or [])
        self.calls: list[Any] = []

    def add(self, judgment: TurnJudgment | None, latency_ms: float = 0.0) -> "FakeLlm":
        self._turns.append(LlmTurn(judgment, latency_ms))
        return self

    async def judge(self, req, *, timeout_ms: float):
        self.calls.append(req)
        turn = self._turns.pop(0) if self._turns else LlmTurn(None)
        if turn.judgment is None:
            # a fast failure still burns a little time, capped at the timeout
            self.clock.advance_to(self.clock.now_ms() + min(turn.latency_ms, timeout_ms))
            return None
        if turn.latency_ms > timeout_ms:  # timed out: the port returns None at the deadline
            self.clock.advance_to(self.clock.now_ms() + timeout_ms)
            return None
        self.clock.advance_to(self.clock.now_ms() + turn.latency_ms)
        return turn.judgment


@dataclass
class FakeStore:
    events: list[dict[str, Any]] = field(default_factory=list)
    _seq: int = 0
    _fenced: bool = False
    _fence_after: int | None = None

    def fence(self) -> None:
        """Simulate a lease takeover: the NEXT append (and every one after) raises StaleLease
        and records nothing (the real append_event rolls back the whole transaction)."""
        self._fenced = True

    def fence_after(self, n: int) -> None:
        """Let the first `n` appends succeed, then fence (takeover mid-interview)."""
        self._fence_after = n

    async def append(self, *, type, payload, generation_epoch, state_update=None) -> int:
        if self._fenced or (self._fence_after is not None and self._seq >= self._fence_after):
            raise StaleLease("fenced")
        self._seq += 1
        self.events.append({
            "seq": self._seq,
            "type": type,
            "payload": payload,
            "generation_epoch": generation_epoch,
            "state_update": dict(state_update) if state_update else None,
        })
        return self._seq

    async def events_after(self, after_seq: int) -> list[dict[str, Any]]:
        return [dict(e) for e in self.events if e["seq"] > after_seq]

    # test helpers -----------------------------------------------------------------------
    def types(self) -> list[str]:
        return [e["type"] for e in self.events]

    def comparable(self) -> list[dict[str, Any]]:
        """The deterministic core of the log (no wall clock, no uuids): what the GATE compares."""
        return [
            {"seq": e["seq"], "type": e["type"], "payload": e["payload"],
             "generation_epoch": e["generation_epoch"], "state_update": e["state_update"]}
            for e in self.events
        ]
