"""S0 regression tests: lock in the checkpoint fixes the app code already carries but the tests did not.

Each test maps to one bullet of the S0 slice in docs/BUILD_PLAN.md and to a pitfall in docs/ENGINEERING_RULES.md /
docs/PROVIDER_FACTS.md. Safety-critical ones were mutation-checked by hand (break the code, watch the
test fail, restore); the mutation is named in each test's docstring.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
import websockets

from app.tools import gnani_checkpoint as cp
from app.voice.gnani import GnaniTTS
from tests import fake_gnani


@pytest.fixture
async def fake():
    async with fake_gnani.start() as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


def _tts_request(text: str) -> str:
    return json.dumps({
        "text": text, "voice": "placeholder", "model": "timbre-v3.0", "language": "en-IN",
        "audio_config": {"sample_rate": 16000, "container": "raw", "encoding": "linear_pcm"},
    })


async def _collect_tts(url: str, voice: str, text: str = "How would you make a payment endpoint safe to retry?"):
    """Drain every message the fake sends for one request, by voice, until the socket goes idle."""
    req = json.loads(_tts_request(text))
    req["voice"] = voice
    msgs: list[dict] = []
    async with websockets.connect(url + "/api/v1/tts", additional_headers={"X-API-Key-ID": "K"}) as ws:
        await ws.send(json.dumps(req))
        while True:
            try:
                msgs.append(json.loads(await asyncio.wait_for(ws.recv(), 0.4)))
            except asyncio.TimeoutError:
                break  # no more messages for this request
    return msgs


# ---------------------------------------------------------------- Fix 1: the double `complete`
async def test_fake_tts_sends_two_completes(fake):
    """Normal voice: first `complete` has is_final and NO request_id; the trailer carries request_id.
    Mutation-checked: revert the fake to a single `complete` -> this test fails."""
    msgs = await _collect_tts(fake, "Shivani")
    types = [m["type"] for m in msgs]
    completes = [m for m in msgs if m["type"] == "complete"]
    assert types[0] == "start" and "audio" in types
    assert len(completes) == 2, types
    assert "request_id" not in completes[0] and completes[0]["data"]["is_final"] is True
    assert completes[1]["request_id"] == "req_fake" and completes[1]["message"] == "Streaming completed"
    assert "data" not in completes[1]  # the trailer carries no audio payload


async def test_fake_tts_single_complete_voice(fake):
    """`SingleComplete` omits the trailer: exactly one complete, no request_id on it."""
    msgs = await _collect_tts(fake, "SingleComplete")
    completes = [m for m in msgs if m["type"] == "complete"]
    assert len(completes) == 1 and "request_id" not in completes[0]
    assert any(m["type"] == "audio" for m in msgs)


async def test_fake_tts_silent_voice(fake):
    """`SilentVoice`: start then BOTH completes, and no audio at all."""
    msgs = await _collect_tts(fake, "SilentVoice")
    types = [m["type"] for m in msgs]
    assert types == ["start", "complete", "complete"]
    assert "request_id" not in msgs[1] and msgs[2]["request_id"] == "req_fake"


# ---------------------------------------------------------------- Fix 2: the stale-trailer bug
async def test_six_requests_on_one_socket_match_fresh_sockets(fake):
    """The reuse hazard: if synth() stopped at the first `complete`, the trailer would stay in the buffer
    and the NEXT request would read it as its own empty answer (one response behind). Six texts in
    DISTINCT length buckets (so each yields distinct audio) must give byte-identical PCM whether sent
    back-to-back on one socket or each on a fresh socket.
    Mutation-checked: make synth() `break` on ANY complete (ignore request_id) -> results shift by one,
    one[1] becomes empty, and both asserts fail."""
    texts = ["x" * n for n in (25, 45, 65, 85, 105, 125)]  # buckets 1..6 -> six distinct audio sizes

    t = GnaniTTS("K", voice="Shivani", url=fake + "/api/v1/tts")
    await t.open()
    reused = [(await t.synth(tx)).pcm for tx in texts]
    await t.close()

    fresh = []
    for tx in texts:
        f = GnaniTTS("K", voice="Shivani", url=fake + "/api/v1/tts")
        await f.open()
        fresh.append((await f.synth(tx)).pcm)
        await f.close()

    assert reused == fresh                       # no shift, no stale trailer leaking forward
    assert all(reused)                           # every request returned audio
    assert len({len(p) for p in reused}) == 6    # the six buckets really are distinct sizes


# ---------------------------------------------------------------- Fix 3: single complete + grace period
async def test_single_complete_finishes_after_grace(fake, monkeypatch):
    """A server that sends only one `complete` must still finish, via the grace-period timeout.
    Mutation-checked: in synth()'s TimeoutError handler, `raise` instead of `break` -> synth raises
    and this test errors."""
    monkeypatch.setattr("app.voice.gnani.COMPLETE_GRACE_S", 0.05)
    t = GnaniTTS("K", voice="SingleComplete", url=fake + "/api/v1/tts")
    await t.open()
    started = time.monotonic()
    r = await t.synth("How would you make a payment endpoint safe to retry?")
    elapsed = time.monotonic() - started
    await t.close()
    assert r.n_chunks >= 1 and r.pcm and r.messages[-1] == "complete"
    assert elapsed < 1.0  # waited ~grace (0.05 s), not the 15 s recv timeout


# ---------------------------------------------------------------- Fix 4: read_events stamps AFTER await
async def test_read_events_stamps_arrival_after_await():
    """docs/ENGINEERING_RULES.md pitfall 1: `(time.monotonic(), await s.recv())` stamps BEFORE the await. read_events must
    assign the awaited value first, then stamp, so 0.2 s between messages gives stamps ~0.2/0.4/0.6, not
    0.0/0.2/0.4. Mutation-checked: collapse read_events to `sink.append((time.monotonic(), await s.recv()))`
    -> the first stamp becomes ~0.0 and the assertion fails."""
    class Stub:
        def __init__(self) -> None:
            self.i = 0

        async def recv(self) -> dict:
            await asyncio.sleep(0.2)
            self.i += 1
            if self.i > 3:
                raise RuntimeError("closed")
            return {"type": "transcript", "i": self.i}

    sink: list = []
    t0 = time.monotonic()
    await cp.read_events(Stub(), sink)
    stamps = [t - t0 for t, _ in sink]
    assert len(stamps) == 3, stamps
    for k, s in enumerate(stamps, start=1):
        assert abs(s - 0.2 * k) < 0.1, stamps  # ~0.2, 0.4, 0.6 -- NOT 0.0, 0.2, 0.4


# ---------------------------------------------------------------- Fix 5: checkpoint vs SilentVoice
async def test_checkpoint_against_silent_voice_is_inconclusive(fake):
    """Empty TTS audio must be diagnosed, not averaged. T1 flags NO AUDIO, G2 refuses to print the -1
    sentinel, T4 fails (nothing to cut), S2 fails with the response shape, and the verdict is INCONCLUSIVE
    (not NO-GO) -- empty audio is not yet evidence against the provider.
    Mutation-checked: let the -1 sentinel into the latency list
    (`first = [r.first_chunk_ms for r in results]`) -> G2.measured then contains '-1' and the assert fails."""
    o = cp.build_parser().parse_args([
        "--api-key", "K", "--voice", "SilentVoice",
        "--stt-url", fake + "/stt/v3/stream", "--tts-url", fake + "/api/v1/tts", "--n", "3",
    ])
    rows = await cp.run_checkpoint(o)
    by = {r.id: r for r in rows}

    assert by["T1"].status == "FAIL" and "NO AUDIO at request index" in by["T1"].note
    assert by["G2"].status == "FAIL" and "-1" not in by["G2"].measured
    assert by["T4"].status == "FAIL"
    assert by["S2"].status == "FAIL" and "response shape" in by["S2"].note
    assert "S1" not in by  # S2 bailed out before the STT connect row
    assert cp.verdict(rows).startswith("**INCONCLUSIVE")


async def test_diagnose_tts_returns_rows_d0_through_d5(fake):
    """`--diagnose-tts` must always yield the D0-D5 experiment rows, whatever the audio looks like."""
    o = cp.build_parser().parse_args([
        "--api-key", "K", "--voice", "SilentVoice",
        "--stt-url", fake + "/stt/v3/stream", "--tts-url", fake + "/api/v1/tts",
        "--diag-delay", "0",  # skip D4's inter-request pauses
    ])
    ids = {r.id for r in await cp.diagnose_tts(o)}
    assert {"D0", "D1", "D2", "D3", "D4", "D5"} <= ids


# ---------------------------------------------------------------- Fix 6: diagnostic rows + G1 w/o processing
async def test_checkpoint_emits_full_diagnostic_rows(fake):
    """The raw-timeline and full-transcript rows must be present for later debugging."""
    o = cp.build_parser().parse_args([
        "--api-key", "K", "--stt-url", fake + "/stt/v3/stream", "--tts-url", fake + "/api/v1/tts",
        "--n", "6", "--pace", "0.02",
    ])
    by = {r.id: r for r in await cp.run_checkpoint(o)}
    for rid in ("S3t", "S3x", "S4t", "S4x", "S4b"):
        assert rid in by, rid
    assert by["G1"].measured.startswith("p50") and "(n=5)" in by["G1"].measured  # all five turns timed


async def test_g1_computed_when_server_sends_no_processing(fake, monkeypatch):
    """The field server sent no `processing` message; G1 (end-of-speech -> transcript) is built from
    transcripts and OUR audio clock, so it must still be computed.
    Mutation-checked: gate the g1 loop on `if procs:` -> with processing suppressed, G1 goes empty/SKIP
    and this test fails."""
    monkeypatch.setattr(fake_gnani, "STT_SEND_PROCESSING", False)
    o = cp.build_parser().parse_args([
        "--api-key", "K", "--stt-url", fake + "/stt/v3/stream", "--tts-url", fake + "/api/v1/tts",
        "--n", "6", "--pace", "0.02",
    ])
    by = {r.id: r for r in await cp.run_checkpoint(o)}
    assert "0 processing" in by["S3"].measured          # the fake really sent none
    assert by["G1"].measured.startswith("p50") and "(n=5)" in by["G1"].measured  # still timed all five turns
