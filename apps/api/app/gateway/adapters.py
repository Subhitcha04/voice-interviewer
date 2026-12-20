"""Concrete adapters: the S1 voice classes (SttSession, TtsPool/GnaniTTS) behind the S2 ports.

Time: the runner reads `Clock.now_ms()` and asks `SttPort.next_within(deadline_ms)`. In production
the clock is `RealClock` (monotonic) and next_within is an asyncio timeout on a queue.

TTS design (measured facts in docs/PROVIDER_FACTS.md): Gnani synthesises faster than real time, but
the runner needs the per-sentence DURATIONS when `speak()` returns (to cut `spoken_text` on barge-in).
So `speak()` streams each PCM chunk to the client the moment it arrives, awaits the end of synthesis,
and returns exact durations derived from the byte counts (16 kHz PCM16 = 32 bytes/ms). `total_ms` is
what is still left to PLAY (audio length minus the time since the first chunk), so the runner's
"agent finished" deadline lines up with the real end of playback. The one cost: `played_ms` the runner
computes starts after synthesis, so it can UNDER-report what the candidate heard; spoken_text then
errs on the safe side (claims less was heard, never more).
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Protocol

from app.engine.ports import SttEvent, SttFinal, SttSpeechStart, SttUnavailable
from app.voice.gnani import GnaniTTS
from app.voice.stt_session import Final, SpeechStart, SttSession
from app.voice.tts_pool import TtsPool

BYTES_PER_MS = 32  # 16 kHz * 2 bytes


class RealClock:
    """Monotonic clock. `speed` > 1 compresses time (tests only: a 20 s silence nudge in 0.1 s);
    production always uses 1.0."""

    def __init__(self, speed: float = 1.0):
        self.speed = speed

    def now_ms(self) -> float:
        return time.monotonic() * 1000.0 * self.speed

    def real_seconds(self, clock_ms: float) -> float:
        return clock_ms / 1000.0 / self.speed


class AudioSink(Protocol):
    def on_audio(self, pcm: bytes) -> None: ...
    def on_flush(self) -> None: ...


class Voice(Protocol):
    """What the gateway needs from the provider side. `stt` is an SttPort, `tts` a TtsPort."""

    stt: "SttAdapter"
    tts: "TtsAdapter"

    async def start(self, sink: AudioSink) -> None: ...
    async def feed(self, pcm: bytes) -> None: ...
    async def aclose(self) -> None: ...


_FAIL = object()


class SttAdapter:
    """SttSession -> SttPort. One pump task (owned here, cancelled in aclose) moves provider events
    into a queue so `next_within` can time out without ever cancelling the session's iterator."""

    def __init__(self, session: SttSession, clock: RealClock | None = None):
        self._s = session
        self._clock = clock or RealClock()
        self._q: asyncio.Queue = asyncio.Queue()
        self._pump: asyncio.Task | None = None
        self._failed = False

    async def start(self) -> None:
        await self._s.start()
        self._pump = asyncio.create_task(self._run(), name="stt-pump")

    async def _run(self) -> None:
        try:
            async for ev in self._s:
                if isinstance(ev, SpeechStart):
                    self._q.put_nowait(SttSpeechStart(at_ms=ev.at_ms))
                elif isinstance(ev, Final):
                    self._q.put_nowait(SttFinal(
                        text=ev.text, start_ms=max(0.0, ev.audio_end_ms - ev.audio_ms),
                        end_ms=ev.audio_end_ms, cut_reason=ev.cut_reason))
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        self._q.put_nowait(_FAIL)   # stream ended or SttSession gave up reconnecting

    def fail(self) -> None:
        """The client connection is gone: wake the runner with SttUnavailable so it pauses (Scenario D)."""
        self._q.put_nowait(_FAIL)

    async def next_within(self, deadline_ms: float) -> SttEvent | None:
        if self._failed:
            raise SttUnavailable("stt unavailable")
        item = None
        try:
            item = self._q.get_nowait()
        except asyncio.QueueEmpty:
            timeout = self._clock.real_seconds(deadline_ms - self._clock.now_ms())
            if timeout > 0:
                try:
                    item = await asyncio.wait_for(self._q.get(), timeout)
                except asyncio.TimeoutError:
                    return None
        if item is None:
            return None
        if item is _FAIL:
            self._failed = True
            raise SttUnavailable("stt unavailable")
        return item

    async def commit(self) -> None:
        await self._s.commit()

    async def feed(self, pcm: bytes) -> None:
        await self._s.feed(pcm)

    async def aclose(self) -> None:
        await self._s.close()
        if self._pump is not None:
            self._pump.cancel()
            try:
                await self._pump
            except (asyncio.CancelledError, Exception):
                pass


class _Handle:
    def __init__(self, adapter: "TtsAdapter", durations_ms: list[int], total_ms: int):
        self._adapter = adapter
        self.durations_ms = durations_ms
        self.total_ms = total_ms
        self.cancelled = False

    def cancel(self) -> None:
        """Barge-in: tell the client to drop buffered agent audio. Synthesis is already finished
        (speak() returned), so there is no provider socket to close."""
        if not self.cancelled:
            self.cancelled = True
            self._adapter.flush()


class TtsAdapter:
    def __init__(self, make_tts: Callable[[], GnaniTTS], clock: RealClock | None = None):
        self._clock = clock or RealClock()
        self._pool = TtsPool(make_tts, on_chunk=self._chunk)
        self._sink: AudioSink | None = None
        self._bytes = 0
        self._first_ms: float | None = None
        self._carry = b""

    async def start(self, sink: AudioSink) -> None:
        self._sink = sink
        await self._pool.start()

    def flush(self) -> None:
        if self._sink is not None:
            self._sink.on_flush()

    def _chunk(self, b: bytes) -> None:
        if self._first_ms is None:
            self._first_ms = self._clock.now_ms()
        self._bytes += len(b)
        data = self._carry + b
        keep = len(data) - (len(data) % 2)       # a client must never see half a sample
        self._carry = data[keep:]
        if keep and self._sink is not None:
            self._sink.on_audio(data[:keep])

    async def speak(self, sentences: list[str]) -> _Handle:
        durations: list[int] = []
        self._first_ms, self._carry = None, b""
        for s in sentences:
            self._bytes = 0
            h = await self._pool.speak([s])
            try:
                await h.wait()
            except asyncio.CancelledError:
                h.cancel()
                raise
            if h.error is not None:
                raise RuntimeError("tts failed") from h.error
            durations.append(self._bytes // BYTES_PER_MS)
        elapsed = 0.0 if self._first_ms is None else self._clock.now_ms() - self._first_ms
        return _Handle(self, durations, max(0, int(sum(durations) - elapsed)))

    async def aclose(self) -> None:
        await self._pool.aclose()


class GnaniVoice:
    """The real thing: SttSession + TtsPool. Tests and the GATE script point it at tests/fake_gnani."""

    def __init__(self, stt_session: SttSession, make_tts: Callable[[], GnaniTTS], clock: RealClock | None = None):
        self.stt = SttAdapter(stt_session, clock)
        self.tts = TtsAdapter(make_tts, clock)

    async def start(self, sink: AudioSink) -> None:
        await self.stt.start()
        try:
            await self.tts.start(sink)
        except BaseException:
            await self.stt.aclose()
            raise

    async def feed(self, pcm: bytes) -> None:
        await self.stt.feed(pcm)

    async def aclose(self) -> None:
        await self.stt.aclose()
        await self.tts.aclose()
