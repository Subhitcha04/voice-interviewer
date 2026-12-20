"""S1 voice-core acceptance tests: Reframer, SttSession, TtsPool.

Each test maps to a BUILD_PLAN S1 acceptance bullet. Safety-critical tests name the mutation
they were hand-checked against (break the code, watch it fail, restore) in their docstring.

Real-socket tests run against tests/fake_gnani, which follows the documented protocol and the
measured facts in docs/PROVIDER_FACTS.md. They say nothing about real Gnani latency.
"""
from __future__ import annotations

import asyncio
import random
import time

import pytest

from app.voice.frames import Reframer
from app.voice.gnani import FRAME_BYTES, GnaniTTS, stt_headers
from app.voice.stt_session import Final, SpeechStart, SttSession
from app.voice.tts_pool import TtsPool
from tests import fake_gnani

LOUD = (8000).to_bytes(2, "little", signed=True) * 512   # 1024-byte frame, RMS 8000 > fake threshold
SILENCE = b"\x00" * FRAME_BYTES


@pytest.fixture(autouse=True)
def _reset_fake_knobs():
    fake_gnani.reset_knobs()
    yield
    fake_gnani.reset_knobs()


@pytest.fixture
async def fake():
    async with fake_gnani.start() as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


# ======================================================================= Reframer
def test_reframer_byte_exact_round_trip_random_chunks():
    """Property: arbitrary chunk sizes in -> exact 1,024-byte frames out, bytes neither lost nor
    reordered, remainder carried, flush pads only the tail. 300 randomized trials.
    Mutation-checked: in push(), `del self._buf[:]` (drop the carry) instead of `del self._buf[:n*fb]`
    -> carried bytes vanish and the round-trip assertion fails."""
    rng = random.Random(20261220)
    for _ in range(300):
        total = bytes(rng.getrandbits(8) for _ in range(rng.randint(0, 6000)))
        rf = Reframer(frame_bytes=FRAME_BYTES)
        out = bytearray()
        pos = 0
        while pos < len(total):
            n = rng.randint(0, 400)
            for frame in rf.push(total[pos : pos + n]):
                assert len(frame) == FRAME_BYTES
                out.extend(frame)
            pos += n
        rem = len(total) % FRAME_BYTES
        assert bytes(out) == total[: len(total) - rem]       # in order, byte-exact, nothing reordered
        assert len(out) % FRAME_BYTES == 0
        assert rf.pending == rem
        flushed = rf.flush()
        if rem:
            assert len(flushed) == 1 and len(flushed[0]) == FRAME_BYTES
            assert flushed[0][:rem] == total[len(out) :]      # real tail bytes preserved
            assert flushed[0][rem:] == b"\x00" * (FRAME_BYTES - rem)  # zero-padded only
        else:
            assert flushed == []
        assert rf.pending == 0


def test_reframer_exact_multiple_and_empty():
    rf = Reframer(frame_bytes=FRAME_BYTES)
    assert rf.push(b"") == []
    frames = rf.push(b"\x01" * (FRAME_BYTES * 3))
    assert len(frames) == 3 and rf.pending == 0 and rf.flush() == []


# ======================================================================= SttSession helpers
async def _first_final(session: SttSession, timeout: float = 5.0) -> Final:
    async def run() -> Final:
        async for ev in session:
            if isinstance(ev, Final):
                return ev
        raise AssertionError("stream ended before any Final")
    return await asyncio.wait_for(run(), timeout)


async def _drain(session: SttSession, n: int, timeout: float = 5.0) -> list:
    out: list = []
    async def run() -> None:
        async for ev in session:
            out.append(ev)
            if len(out) >= n:
                return
    await asyncio.wait_for(run(), timeout)
    return out


class _StubStream:
    """In-memory stand-in for GnaniSTTStream: emits scripted messages 0.2 s apart, then blocks."""

    def __init__(self, url: str, headers: dict) -> None:
        self._msgs = [
            {"type": "speech_start", "utterance_id": "u1"},
            {"type": "transcript", "text": "payment retry", "audio_duration_ms": 320,
             "segment_index": 1, "utterance_id": "u1", "cut_reason": "silence"},
        ]
        self._i = 0

    async def open(self, timeout: float = 10.0) -> dict:
        return {"type": "connected"}

    async def recv(self, timeout: float | None = None) -> dict:
        await asyncio.sleep(0.2)
        if self._i >= len(self._msgs):
            await asyncio.sleep(3600)  # idle; the reader is cancelled on close()
        m = self._msgs[self._i]
        self._i += 1
        return m

    async def send_frame(self, frame: bytes) -> None: ...
    async def commit(self) -> None: ...
    async def close(self) -> None: ...


async def test_stt_fields_and_arrived_stamped_after_await():
    """Final/SpeechStart carry the transcript + our audio-clock fields, and arrived_at is stamped
    AFTER the recv await, so two messages 0.2 s apart give stamps ~0.2 and ~0.4 (docs/ENGINEERING_RULES.md pitfall 1).
    Mutation-checked: stamp before the await (`arrived = clock(); raw = await s.recv()`) -> the first
    stamp collapses to ~0.0 and the lower-bound assertion fails."""
    t0 = time.monotonic()
    session = SttSession("ws://stub", {}, make_stream=_StubStream, backoff=())
    await session.start()
    try:
        ss, fin = await _drain(session, 2)
    finally:
        await session.close()
    assert isinstance(ss, SpeechStart) and ss.utterance_id == "u1"
    assert isinstance(fin, Final)
    assert fin.text == "payment retry" and fin.audio_ms == 320 and fin.cut_reason == "silence"
    assert fin.segment_index == 1 and fin.audio_end_ms == 0.0  # no frames fed in this test
    assert 0.15 < ss.arrived_at - t0 < 0.35      # ~0.2, NOT ~0.0
    assert 0.35 < fin.arrived_at - t0 < 0.55      # ~0.4
    assert session._reader.done()                  # reader task cleaned up, no leak


async def test_stt_keep_window_trims_oldest_keeps_recent():
    """On a final the ring is trimmed to the most recent `keep_frames`, NOT the oldest. This is what
    makes a drop just after a final replay the NEXT utterance's onset (kept) instead of losing it.
    Mutation-checked: pop from the right (`self._ring.pop()`) instead of popleft -> the oldest frames
    survive and the most-recent assertion fails."""
    session = SttSession("ws://stub", {}, keep_frames=5)  # reader not started; feed buffers only
    frames = [bytes([i]) * FRAME_BYTES for i in range(1, 13)]
    for f in frames:
        await session.feed(f)
    assert len(session._ring) == 12
    session._translate({"type": "transcript", "text": "x", "audio_duration_ms": 0}, 0.0)
    assert len(session._ring) == 5
    assert list(session._ring) == frames[-5:]   # the five NEWEST frames are kept


async def test_stt_normal_turn_final(fake):
    """A plain turn against the fake: speech then silence -> one Final whose audio_ms is the
    measured speech duration and whose audio_end_ms (our clock) is at least that."""
    session = SttSession(fake + "/stt/v3/stream?tag=normal", stt_headers("K", session_id="s-norm"))
    await session.start()
    try:
        for _ in range(10):
            await session.feed(LOUD)
        for _ in range(25):
            await session.feed(SILENCE)
        fin = await _first_final(session)
    finally:
        await session.close()
    assert fin.text and fin.audio_ms == 10 * 32           # 10 loud frames x 32 ms
    assert fin.audio_end_ms >= fin.audio_ms
    assert session.reconnects == 0 and session._reader.done()


async def test_stt_commit_forces_a_final(fake):
    """commit() forces a final mid-speech without waiting for the silence window; per PROVIDER_FACTS
    the server marks it cut_reason='flush'. The fake mirrors that."""
    session = SttSession(fake + "/stt/v3/stream?tag=commit", stt_headers("K", session_id="s-commit"))
    await session.start()
    try:
        for _ in range(6):
            await session.feed(LOUD)      # speech, but NO trailing silence -> VAD would not flush
        await session.commit()
        fin = await _first_final(session)
    finally:
        await session.close()
    assert fin.cut_reason == "flush" and fin.audio_ms == 6 * 32
    assert session._reader.done()


async def test_stt_recovers_from_mid_stream_drop_with_no_lost_words(fake):
    """The socket drops after 5 frames (mid-utterance, before any final). SttSession reconnects and
    replays the ring buffer, so the surviving socket still transcribes all 12 loud frames -> no words
    lost (audio_ms == 12x32).
    Mutation-checked: make _reconnect skip `await self._replay(new)` -> the new socket starts empty,
    sees only the frames fed after reconnect, and audio_ms comes back short (<< 384)."""
    url = fake + "/stt/v3/stream?tag=drop1&drop_after_frames=5"
    session = SttSession(url, stt_headers("K", session_id="s-drop"), backoff=(0.01, 0.02))
    await session.start()
    try:
        for _ in range(12):
            await session.feed(LOUD)
            await asyncio.sleep(0)         # let the reader notice the drop and reconnect
        for _ in range(25):
            await session.feed(SILENCE)
            await asyncio.sleep(0)
        fin = await _first_final(session)
    finally:
        await session.close()
    assert session.reconnects >= 1
    assert fin.audio_ms == 12 * 32          # every loud frame survived the drop
    assert session._reader.done()


async def test_stt_rotate_mid_utterance_loses_no_words(fake):
    """rotate() swaps to a fresh socket in the middle of an utterance; the ring replay means the new
    socket still sees all 12 loud frames.
    Mutation-checked: drop the `await self._replay(new)` line in rotate() -> audio_ms is short."""
    url = fake + "/stt/v3/stream?tag=rot1"
    session = SttSession(url, stt_headers("K", session_id="s-rot"))
    await session.start()
    try:
        for _ in range(8):
            await session.feed(LOUD)
        await session.rotate()
        for _ in range(4):
            await session.feed(LOUD)
        for _ in range(25):
            await session.feed(SILENCE)
        fin = await _first_final(session)
    finally:
        await session.close()
    assert fin.audio_ms == 12 * 32
    assert session._reader.done()


async def test_stt_15min_cap_close_1001_triggers_reconnect(fake):
    """The server simulates the 15-minute cap by closing 1001 mid-stream. SttSession reconnects
    automatically and replays the ring, so no words are lost across the boundary."""
    url = fake + "/stt/v3/stream?tag=cap1&close_1001_after_ms=30"
    session = SttSession(url, stt_headers("K", session_id="s-cap"), backoff=(0.01,))
    await session.start()
    try:
        for _ in range(12):
            await session.feed(LOUD)        # buffered in the ring; no silence yet, so no final
        await asyncio.sleep(0.2)            # the 30 ms cap closes 1001; reader reconnects + replays
        assert session.reconnects >= 1
        for _ in range(25):
            await session.feed(SILENCE)     # flush on the reconnected socket
        fin = await _first_final(session)
    finally:
        await session.close()
    assert fin.audio_ms == 12 * 32          # every loud frame survived the cap boundary
    assert session._reader.done()


# ======================================================================= TtsPool
async def test_tts_pool_speaks_and_reuses_active_socket(fake):
    """Happy path: speak() streams chunks for every sentence and the active socket is reused for
    the next sentence (no reopen on normal completion)."""
    chunks: list[bytes] = []
    pool = TtsPool(lambda: GnaniTTS("K", voice="Shivani", url=fake + "/api/v1/tts"),
                   on_chunk=chunks.append)
    await pool.start()
    assert pool.opens == 2  # active + warm spare
    try:
        h = await pool.speak(["How would you design a retry-safe payment endpoint?",
                              "Walk me through the idempotency key."])
        await h.wait()
        assert h.error is None and h.chunks >= 2 and len(chunks) == h.chunks
        assert pool.opens == 2  # no extra opens on a clean speak
    finally:
        await pool.aclose()
    assert pool._bg == set() and pool._active is None


async def test_tts_cancel_is_fast_and_next_speak_uses_warm_spare(fake):
    """Barge-in: cancel() returns in < 50 ms and promotes the already-open spare, so the next speak
    starts on a warm socket with no reopen delay.
    Mutation-checked: in _retire(), set `self._active = None` instead of promoting the spare ->
    the next speak must open a fresh socket, so h2._sock is NOT spare_before and the assert fails."""
    chunks: list[bytes] = []
    pool = TtsPool(lambda: GnaniTTS("K", voice="Shivani", url=fake + "/api/v1/tts?chunk_delay_ms=25"),
                   on_chunk=chunks.append)
    await pool.start()
    spare_before = pool._spare
    try:
        h = await pool.speak(["This is a deliberately long sentence that streams many audio chunks "
                              "so that there is still synthesis in flight when we cancel it."])
        await asyncio.sleep(0.06)            # let a couple of chunks arrive
        t = time.monotonic()
        h.cancel()
        cancel_ms = (time.monotonic() - t) * 1000
        assert cancel_ms < 50, cancel_ms
        assert pool._active is spare_before   # promoted the warm spare synchronously

        h2 = await pool.speak(["Second utterance on the promoted socket."])
        assert h2._sock is spare_before       # warm socket reused: no reopen delay
        await h2.wait()
        assert h2.error is None and h2.chunks >= 1
    finally:
        await pool.aclose()
    assert pool._bg == set() and pool._active is None


async def test_tts_dead_spare_replaced_silently(fake):
    """If the spare socket died while idle, promoting it yields a dead active; speak() detects that
    and opens a fresh one silently rather than failing."""
    pool = TtsPool(lambda: GnaniTTS("K", voice="Shivani", url=fake + "/api/v1/tts"))
    await pool.start()
    try:
        # kill both sockets as if they had dropped while idle
        await pool._active.close()
        await pool._spare.close()
        h = await pool.speak(["The pool should recover from two dead sockets."])
        await h.wait()
        assert h.error is None and h.chunks >= 1
    finally:
        await pool.aclose()
    assert pool._bg == set()
