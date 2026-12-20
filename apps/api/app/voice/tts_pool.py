"""TtsPool: one active Gnani TTS socket plus one warm spare.

Why a spare (PROVIDER_FACTS): closing a socket is the ONLY way to cancel a synthesis
(barge-in), and reopening cost p95 313 ms in one run and 1047 ms in another. So on cancel we
promote the already-open spare instantly -- the next utterance starts with no reopen delay --
and open a replacement spare in the background. A spare that died while idle is replaced silently.

`speak(sentences)` streams PCM chunks to a callback and returns a handle; `handle.cancel()`
returns immediately (it only swaps references and schedules background work).
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable

from app.voice.gnani import GnaniTTS

OnChunk = Callable[[bytes], None]


def _alive(t: GnaniTTS | None) -> bool:
    ws = getattr(t, "ws", None)
    if ws is None:
        return False
    state = getattr(ws, "state", None)
    return state is None or getattr(state, "name", "") == "OPEN"


class SpeakHandle:
    def __init__(self, pool: "TtsPool", sock: GnaniTTS, sentences: list[str], on_chunk: OnChunk | None):
        self._pool = pool
        self._sock = sock
        self._sentences = sentences
        self._on_chunk = on_chunk
        self._cancelled = False
        self._done = asyncio.Event()
        self.chunks = 0
        self.error: BaseException | None = None
        self._task: asyncio.Task | None = None  # set by the pool

    def _emit(self, b: bytes) -> None:
        self.chunks += 1
        if self._on_chunk is not None:
            self._on_chunk(b)

    async def _run(self) -> None:
        try:
            for s in self._sentences:
                if self._cancelled:
                    break
                await self._sock.synth(s, on_chunk=self._emit)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if not self._cancelled:
                self.error = e  # a genuine failure, not our own barge-in close
        finally:
            self._done.set()

    def cancel(self) -> None:
        """Barge-in. Synchronous and fast: promote the warm spare, retire this socket and
        refill the spare in the background. The in-flight synth ends when its socket closes."""
        if self._cancelled:
            return
        self._cancelled = True
        self._pool._retire(self._sock)

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def done(self) -> bool:
        return self._done.is_set()

    async def wait(self) -> None:
        await self._done.wait()


class TtsPool:
    def __init__(self, make_tts: Callable[[], GnaniTTS], *, on_chunk: OnChunk | None = None):
        self._make = make_tts
        self._on_chunk = on_chunk
        self._active: GnaniTTS | None = None
        self._spare: GnaniTTS | None = None
        self._bg: set[asyncio.Task] = set()
        self._current: SpeakHandle | None = None
        self._closing = False
        self._opens = 0

    @property
    def opens(self) -> int:
        """Successful socket opens so far. Tests assert cancel does NOT open synchronously."""
        return self._opens

    async def start(self) -> None:
        self._active = await self._open()
        self._spare = await self._open()

    async def _open(self) -> GnaniTTS:
        t = self._make()
        await t.open()
        self._opens += 1
        return t

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    async def speak(self, sentences: Iterable[str]) -> SpeakHandle:
        if self._active is None or not _alive(self._active):
            # a promoted spare that had died while idle: replace it silently (correctness > latency)
            self._active = await self._open()
        h = SpeakHandle(self, self._active, list(sentences), self._on_chunk)
        self._current = h
        h._task = self._spawn(h._run())
        return h

    def _retire(self, sock: GnaniTTS) -> None:
        if self._active is sock:
            self._active = self._spare   # promote the warm spare instantly
            self._spare = None
        self._spawn(self._close_quietly(sock))
        self._spawn(self._refill())

    async def _refill(self) -> None:
        if self._closing:
            return
        if self._active is None or not _alive(self._active):
            try:
                self._active = await self._open()
            except Exception:
                pass
        if self._spare is None or not _alive(self._spare):
            try:
                self._spare = await self._open()
            except Exception:
                pass  # a dead spare is replaced on the next retire/refill; never fatal

    @staticmethod
    async def _close_quietly(sock: GnaniTTS | None) -> None:
        if sock is not None:
            try:
                await sock.close()
            except Exception:
                pass

    async def aclose(self) -> None:
        self._closing = True  # stops _refill from opening new sockets while we drain
        if self._current is not None and not self._current.done:
            self._current.cancel()
        while self._bg:  # a cancel can spawn more tasks; pop-await-discard until quiescent
            t = next(iter(self._bg))
            try:
                await t
            except Exception:
                pass
            self._bg.discard(t)  # the done-callback only *schedules* a discard; do it now
        await self._close_quietly(self._active)
        await self._close_quietly(self._spare)
        self._active = self._spare = None
