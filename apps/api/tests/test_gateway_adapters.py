"""S3 adapters against tests/fake_gnani: SttAdapter (SttSession -> SttPort) and TtsAdapter (TtsPool -> TtsPort).
The fake follows PROVIDER_FACTS; nothing here says anything about real Gnani latency."""
from __future__ import annotations

import asyncio

import pytest

from app.engine.ports import SttFinal, SttSpeechStart, SttUnavailable
from app.gateway.adapters import BYTES_PER_MS, RealClock, SttAdapter, TtsAdapter
from app.voice.gnani import FRAME_BYTES, GnaniTTS, stt_headers
from app.voice.stt_session import SttSession
from tests import fake_gnani

LOUD = (8000).to_bytes(2, "little", signed=True) * 512
SILENCE = b"\x00" * FRAME_BYTES


@pytest.fixture(autouse=True)
def _reset():
    fake_gnani.reset_knobs()
    yield
    fake_gnani.reset_knobs()


@pytest.fixture
async def fake():
    async with fake_gnani.start() as server:
        yield f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"


class Sink:
    def __init__(self):
        self.audio: list[bytes] = []
        self.flushes = 0

    def on_audio(self, b): self.audio.append(b)
    def on_flush(self): self.flushes += 1


async def test_stt_adapter_maps_events_and_times_out(fake):
    clock = RealClock()
    a = SttAdapter(SttSession(fake + "/stt/v3/stream?tag=ad1", stt_headers("K", session_id="ad1")), clock)
    await a.start()
    try:
        assert await a.next_within(clock.now_ms() + 30) is None           # nothing yet: None at the deadline
        for _ in range(8):
            await a.feed(LOUD)
        for _ in range(25):
            await a.feed(SILENCE)
        ev1 = await a.next_within(clock.now_ms() + 3000)
        ev2 = await a.next_within(clock.now_ms() + 3000)
        assert isinstance(ev1, SttSpeechStart)
        assert isinstance(ev2, SttFinal) and ev2.text and ev2.end_ms >= ev2.start_ms >= 0
    finally:
        await a.aclose()
    assert a._pump.done()


async def test_stt_adapter_fail_wakes_a_blocked_waiter_with_sttunavailable(fake):
    """The gateway calls fail() when the client socket dies so the runner pauses (Scenario D).
    Mutation-checked: make fail() a no-op -> the waiter below is only released by its own 5 s deadline,
    so the 1 s wait_for fires and the test fails."""
    clock = RealClock()
    a = SttAdapter(SttSession(fake + "/stt/v3/stream?tag=ad2", stt_headers("K", session_id="ad2")), clock)
    await a.start()
    try:
        waiter = asyncio.create_task(a.next_within(clock.now_ms() + 5000))
        await asyncio.sleep(0.02)
        a.fail()
        with pytest.raises(SttUnavailable):
            await asyncio.wait_for(waiter, 1.0)
        with pytest.raises(SttUnavailable):                                # sticky
            await a.next_within(clock.now_ms() + 10)
    finally:
        await a.aclose()


async def test_tts_adapter_durations_total_and_audio_even(fake):
    sink = Sink()
    t = TtsAdapter(lambda: GnaniTTS("K", voice="v", url=fake + "/api/v1/tts?tag=t1"))
    await t.start(sink)
    try:
        h = await t.speak(["Tell me about caching in your last system.", "What went wrong?"])
    finally:
        await t.aclose()
    sent = sum(len(b) for b in sink.audio)
    assert all(len(b) % 2 == 0 for b in sink.audio)                      # never half a sample
    assert len(h.durations_ms) == 2 and all(d > 0 for d in h.durations_ms)
    assert abs(sum(h.durations_ms) - sent // BYTES_PER_MS) <= 2          # durations come from the bytes
    assert 0 <= h.total_ms <= sum(h.durations_ms)                        # remaining playback, never more


async def test_tts_adapter_cancel_flushes_client_audio_once(fake):
    sink = Sink()
    t = TtsAdapter(lambda: GnaniTTS("K", voice="v", url=fake + "/api/v1/tts?tag=t2"))
    await t.start(sink)
    try:
        h = await t.speak(["One sentence only."])
        h.cancel()
        h.cancel()
    finally:
        await t.aclose()
    assert sink.flushes == 1


async def test_tts_adapter_two_requests_are_not_one_behind(fake):
    """Pitfall 2 through the adapter: two speaks with different text lengths give different durations."""
    sink = Sink()
    t = TtsAdapter(lambda: GnaniTTS("K", voice="v", url=fake + "/api/v1/tts?tag=t3"))
    await t.start(sink)
    try:
        short = await t.speak(["Hi there."])
        long = await t.speak(["x" * 200 + "."])
    finally:
        await t.aclose()
    assert long.durations_ms[0] > short.durations_ms[0]
