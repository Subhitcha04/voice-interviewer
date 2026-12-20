"""Our Gnani client + checkpoint, exercised against an offline fake that follows the docs.
This validates OUR code paths (headers, framing, message handling, analysis maths).
It says nothing about real Gnani latency; that is what the Day-1 run is for."""
import asyncio

import pytest

from app.tools import gnani_checkpoint as cp
from app.voice.gnani import FRAME_BYTES, GnaniError, GnaniSTTStream, GnaniTTS, stt_headers
from tests import fake_gnani


@pytest.fixture
async def fake():
    async with fake_gnani.start() as server:
        port = server.sockets[0].getsockname()[1]
        yield f"ws://127.0.0.1:{port}"


def test_stt_headers_follow_docs():
    h = stt_headers("KEY", session_id="s1", silence_ms=700)
    assert h["x-api-key-id"] == "KEY" and h["language_code"] == "en-IN" and h["model"] == "prisma-v3.0"
    assert h["x-min-silence-ms"] == "700" and h["x-sample-rate"] == "16000" and h["x-api-request-id"] == "s1"
    assert "keyterms" not in h


def test_pad_trim_and_percentile_helpers():
    assert len(cp.pad_to_frames(b"\x01\x00" * 100)) == FRAME_BYTES
    assert len(cp.pad_to_frames(b"\x00" * FRAME_BYTES)) == FRAME_BYTES
    assert cp.trim_silence(cp.silence(500)) == b""
    import math
    from array import array
    tone = array("h", (int(8000 * math.sin(i / 5)) for i in range(16000))).tobytes()
    t = cp.trim_silence(cp.silence(300) + tone + cp.silence(900))
    assert 32000 <= len(t) <= 32000 + 3840  # onset trimmed exactly, 100 ms tail kept, 900 ms silence cut
    assert cp.pct([1, 2, 3, 4, 100], 50) == 3 and cp.pct([1, 2, 3, 4, 100], 95) == 100


async def test_stt_client_rejects_wrong_frame_size(fake):
    s = GnaniSTTStream(fake + "/stt/v3/stream", stt_headers("K", session_id="x"))
    await s.open()
    with pytest.raises(ValueError):
        await s.send_frame(b"\x00" * 1000)
    await s.close()


async def test_tts_client_requests_raw_container_and_collects_pcm(fake):
    t = GnaniTTS("K", voice="Shivani", url=fake + "/api/v1/tts")
    await t.open()
    r = await t.synth("How would you make a payment endpoint safe to retry?")
    assert r.messages[0] == "start" and r.messages[-1] == "complete" and r.n_chunks >= 1
    assert not r.pcm.startswith(b"RIFF") and len(r.pcm) % 2 == 0 and r.first_chunk_ms >= 0
    await t.close()


async def test_tts_error_message_raises(fake):
    t = GnaniTTS("K", voice="BadVoice", url=fake + "/api/v1/tts")
    await t.open()
    with pytest.raises(GnaniError, match="voice"):
        await t.synth("hello")
    await t.close()


async def test_full_checkpoint_against_fake(fake, tmp_path):
    o = cp.build_parser().parse_args([
        "--api-key", "K", "--stt-url", fake + "/stt/v3/stream", "--tts-url", fake + "/api/v1/tts",
        "--n", "6", "--pace", "0.02", "--out", str(tmp_path / "pv.md"),
    ])
    rows = {r.id: r for r in await cp.run_checkpoint(o)}
    # protocol-level checks must all pass against a docs-faithful server
    for rid in ("T1", "T2", "T3", "S1", "S2", "S3", "S4"):
        assert rows[rid].status == "PASS", (rid, rows[rid])
    assert rows["S3"].measured.startswith("5 speech_start, 5 processing, 5 transcript")
    assert "audio_duration_ms" in rows["S6"].measured and "confidence" not in rows["S6"].measured
    md = cp.render(list(rows.values()), o)
    assert "GO" in md and "| S3 |" in md


async def test_checkpoint_reports_tts_failure_cleanly(fake):
    o = cp.build_parser().parse_args(["--api-key", "K", "--voice", "BadVoice", "--stt-url", fake + "/stt/v3/stream",
                                      "--tts-url", fake + "/api/v1/tts", "--n", "2"])
    rows = await cp.run_checkpoint(o)
    assert rows[0].id == "T1" and rows[0].status == "FAIL" and "--voice" in rows[0].note
    assert "NO-GO" in cp.verdict(rows)
