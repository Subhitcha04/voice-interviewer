"""SttSession: a resilient wrapper around one GnaniSTTStream for a live interview.

Responsibilities (BUILD_PLAN S1):
  * `feed(pcm)` reframes arbitrary PCM to exact 1,024-byte frames and streams them.
  * async-iterates `SpeechStart` and `Final` events; times come from OUR OWN audio clock
    (frames fed x 32 ms), because Gnani gives no absolute word times (PROVIDER_FACTS).
  * `commit()` forces a final.
  * survives a socket drop OR the 15-minute server cap (close 1001): reconnect with backoff
    and replay a ring buffer of the audio since the last final, so no words are lost.
  * `rotate()` swaps to a fresh socket losslessly (call at ~14:00, during agent speech).

Gnani emits finals only -- no partials, and in the field no `processing` message
(PROVIDER_FACTS). This class keys off `speech_start` and `transcript` alone.

A single owner task (`_reader`) owns the socket lifecycle; `close()` cancels and awaits it,
so no task or socket leaks.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.voice.frames import Reframer
from app.voice.gnani import FRAME_MS, GnaniSTTStream


@dataclass(frozen=True)
class SpeechStart:
    at_ms: float               # our audio clock when the message arrived
    arrived_at: float          # monotonic stamp, taken AFTER the await (docs/ENGINEERING_RULES.md pitfall 1)
    utterance_id: str | None = None


@dataclass(frozen=True)
class Final:
    text: str
    audio_ms: int              # server audio_duration_ms for the segment
    cut_reason: str | None
    arrived_at: float          # monotonic stamp, taken AFTER the await
    audio_end_ms: float        # our audio clock (frames fed x 32 ms) at arrival
    utterance_id: str | None = None
    segment_index: int | None = None


_CLOSE = object()  # queue sentinel: the reader has finished


class SttSession:
    def __init__(
        self,
        url: str,
        headers: dict[str, str],
        *,
        make_stream: Callable[[str, dict[str, str]], GnaniSTTStream] = GnaniSTTStream,
        backoff: Sequence[float] = (0.5, 1.0, 2.0, 4.0, 8.0),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        max_reconnects: int = 6,
        frame_ms: int = FRAME_MS,
        keep_frames: int = 64,
    ):
        self.url, self.headers = url, headers
        self._make = make_stream
        self._backoff = tuple(backoff)
        self._sleep = sleep
        self._clock = clock
        self._max = max_reconnects
        self._frame_ms = frame_ms
        # On a final we trim the ring but KEEP the most recent `keep_frames` (~2 s at 32 ms). A final
        # arrives up to ~1 s after speech end (PROVIDER_FACTS), by which time the NEXT utterance's
        # onset may already be in the ring; keeping a margin means a drop right after a final replays
        # those recent frames (a harmless duplicate) rather than dropping the new utterance's start.
        self._keep = max(0, keep_frames)

        self._reframer = Reframer()
        self._ring: deque[bytes] = deque()
        self._lock = asyncio.Lock()
        self._stream: GnaniSTTStream | None = None
        self._queue: asyncio.Queue = asyncio.Queue()
        self._reader: asyncio.Task | None = None
        self._frames_sent = 0
        self._reconnects = 0
        self._closing = False
        self._error: BaseException | None = None

    # ---- clock ---------------------------------------------------------------
    @property
    def audio_ms(self) -> float:
        """Position in the candidate's audio timeline: unique frames fed x 32 ms.
        Replayed frames are NOT recounted, so the clock stays monotonic across reconnects."""
        return self._frames_sent * self._frame_ms

    @property
    def reconnects(self) -> int:
        return self._reconnects

    # ---- lifecycle -----------------------------------------------------------
    async def start(self) -> None:
        self._stream = await self._open_fresh()
        self._reader = asyncio.create_task(self._run(), name="stt-reader")

    async def _open_fresh(self) -> GnaniSTTStream:
        s = self._make(self.url, self.headers)
        await s.open()
        return s

    async def close(self) -> None:
        self._closing = True
        s = self._stream
        if s is not None:
            try:
                await s.close()
            except Exception:
                pass
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception):
                pass
        self._queue.put_nowait(_CLOSE)  # guarantee the iterator terminates

    # ---- input ---------------------------------------------------------------
    async def feed(self, pcm: bytes) -> None:
        frames = self._reframer.push(pcm)
        if not frames:
            return
        async with self._lock:
            for f in frames:
                self._ring.append(f)
                self._frames_sent += 1
                await self._try_send(f)

    async def commit(self) -> None:
        async with self._lock:
            if self._stream is not None:
                try:
                    await self._stream.commit()
                except Exception:
                    pass  # a drop mid-commit is recovered like any other drop

    async def _try_send(self, frame: bytes) -> None:
        s = self._stream
        if s is None:
            return
        try:
            await s.send_frame(frame)
        except Exception:
            pass  # the reader will see the drop and replay the ring buffer

    # ---- rotation ------------------------------------------------------------
    async def rotate(self) -> None:
        """Swap to a fresh socket with no lost words. The reader, blocked on the old socket's
        recv(), will see it close, notice the stream already changed, and read the new one."""
        async with self._lock:
            old = self._stream
            new = await self._open_fresh()
            await self._replay(new)
            self._stream = new
        if old is not None:
            try:
                await old.close()
            except Exception:
                pass

    async def _replay(self, s: GnaniSTTStream) -> None:
        for f in list(self._ring):
            await s.send_frame(f)

    @staticmethod
    async def _close_quietly(s: GnaniSTTStream | None) -> None:
        if s is not None:
            try:
                await s.close()
            except Exception:
                pass

    # ---- reader task ---------------------------------------------------------
    async def _run(self) -> None:
        attempt = 0
        try:
            while not self._closing:
                s = self._stream
                assert s is not None
                try:
                    while not self._closing:
                        raw = await s.recv()          # await first ...
                        arrived = self._clock()        # ... then stamp (pitfall 1)
                        self._translate(raw, arrived)
                        attempt = 0                    # real progress: reset the backoff counter
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    if self._closing:
                        break
                    if self._stream is not s:
                        # rotate() already swapped+replayed; just read the new socket
                        attempt = 0
                        continue
                    if attempt >= self._max or not await self._reconnect(attempt):
                        self._error = e
                        break
                    attempt += 1
                else:
                    attempt = 0
        finally:
            self._queue.put_nowait(_CLOSE)

    async def _reconnect(self, attempt: int) -> bool:
        if self._backoff:
            await self._sleep(self._backoff[min(attempt, len(self._backoff) - 1)])
        if self._closing:
            return False
        async with self._lock:
            old = self._stream
            try:
                new = await self._open_fresh()
            except Exception:
                return False
            try:
                await self._replay(new)
                self._stream = new  # swap only once the new socket holds the replayed audio
            except BaseException:
                # replay failed, or close() cancelled us mid-reconnect: don't leak the half-open socket
                await self._close_quietly(new)
                raise
            self._reconnects += 1
        if old is not None:
            try:
                await old.close()
            except Exception:
                pass
        return True

    def _translate(self, raw: dict, arrived: float) -> None:
        t = raw.get("type")
        if t == "speech_start":
            self._queue.put_nowait(SpeechStart(self.audio_ms, arrived, raw.get("utterance_id")))
        elif t == "transcript":
            self._queue.put_nowait(Final(
                text=raw.get("text", ""),
                audio_ms=int(raw.get("audio_duration_ms") or 0),
                cut_reason=raw.get("cut_reason"),
                arrived_at=arrived,
                audio_end_ms=self.audio_ms,
                utterance_id=raw.get("utterance_id"),
                segment_index=raw.get("segment_index"),
            ))
            # Words up to here are transcribed: trim the ring but keep the most recent frames (see
            # `keep_frames`). This runs synchronously in the reader (no await), so it never races
            # feed()'s appends, and it can only ever leave a harmless duplicate, never lose audio.
            while len(self._ring) > self._keep:
                self._ring.popleft()
        # 'processing', 'connected', 'error' carry no words: ignored (a real close drives reconnect)

    # ---- async iteration -----------------------------------------------------
    def __aiter__(self) -> "SttSession":
        return self

    async def __anext__(self):
        item = await self._queue.get()
        if item is _CLOSE:
            if self._error is not None:
                raise self._error
            raise StopAsyncIteration
        return item
