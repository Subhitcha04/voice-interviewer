"""Day-1 Gnani checkpoint (blueprint task 1, tests S1-S4, S8, T1-T5, G1-G3).

    python -m app.tools.gnani_checkpoint --out ../../docs/provider-validation.md

Needs GNANI_API_KEY. Self-contained: it synthesises its own test speech with Timbre and loops it
into Prisma, so no WAV is needed. That costs a few hundred TTS characters. Skip STT with --skip-stt.

WHAT THIS CAN AND CANNOT TELL YOU
  * Latency and protocol behaviour: yes, from wherever you run it. Run it from the region you will
    deploy to; numbers from home Wi-Fi are pessimistic by one network RTT, and that is fine.
  * Accuracy: NO. TTS->STT loopback is clean synthetic speech. Word-match is printed as INFO only.
    Test real accented, noisy answers by hand before you trust turn-taking.

PITFALLS (annotated where they bite):
  * Frames MUST be paced in real time. --pace < 1 exists only for the offline fake-server test;
    against the real service it makes VAD and latency numbers meaningless.
  * The sender uses an ABSOLUTE schedule (t0 + i * 32 ms), not sleep(32 ms) per frame. Per-frame
    sleeps accumulate drift (~1 ms/frame -> 1 s late after 30 s) and look like server latency.
"""
from __future__ import annotations

import argparse
import asyncio
import math
import os
import platform
import re
import sys
import time
from array import array
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import websockets

from app.voice.gnani import (
    FRAME_BYTES, FRAME_MS, SAMPLE_RATE, STT_URL, TTS_URL, GnaniError, GnaniSTTStream, GnaniTTS, stt_headers,
)

SENTENCES = [
    "Hello, and welcome to your technical interview. I am an AI interviewer.",
    "Tell me about a recent project where you designed a backend service.",
    "How would you make a payment endpoint safe to retry?",
    "What happens to your system when the database becomes slow?",
    "Walk me through how you would monitor this service in production.",
    "Thanks for that. Let's move on to the next topic.",
    "Can you explain the trade-off between consistency and availability here?",
    "Suppose two requests arrive at the same moment. What goes wrong?",
    "How do you decide when a cache is worth the added complexity?",
    "Give me an example of a bug that was hard to reproduce.",
    "That's all my questions. Thank you for your time today.",
    "Take your time. Would you like me to repeat or rephrase the question?",
]
UTTERANCES = SENTENCES[1:6]  # five ~3-5 s utterances for the S3 loopback


# ----------------------------------------------------------------------------- audio helpers
def _samples(pcm: bytes) -> array:
    a = array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def rms(pcm: bytes) -> float:
    a = _samples(pcm)
    return math.sqrt(sum(x * x for x in a) / len(a)) if a else 0.0


def silence(ms: int) -> bytes:
    return b"\x00\x00" * (SAMPLE_RATE * ms // 1000)


def trim_silence(pcm: bytes, thr: float = 400.0, win_ms: int = 10, tail_keep_ms: int = 100) -> bytes:
    """Cut leading silence exactly at onset (so G3 knows the true speech start) and trailing silence."""
    w = SAMPLE_RATE * win_ms // 1000 * 2
    wins = [pcm[i : i + w] for i in range(0, len(pcm), w)]
    loud = [i for i, x in enumerate(wins) if len(x) == w and rms(x) > thr]
    if not loud:
        return b""
    start = loud[0] * w
    end = min(len(pcm), (loud[-1] + 1) * w + SAMPLE_RATE * tail_keep_ms // 1000 * 2)
    return pcm[start:end]


def pad_to_frames(pcm: bytes) -> bytes:
    rem = len(pcm) % FRAME_BYTES
    return pcm + b"\x00" * (FRAME_BYTES - rem if rem else 0)  # server rejects short frames


def build_stream(utts: list[bytes], gap_ms: int, lead_ms: int = 500, tail_ms: int = 1500):
    parts, onsets, pos = [silence(lead_ms)], [], len(silence(lead_ms))
    for k, u in enumerate(utts):
        onsets.append(pos // 2)  # sample index of true onset
        parts.append(u)
        pos += len(u)
        g = silence(gap_ms if k < len(utts) - 1 else tail_ms)
        parts.append(g)
        pos += len(g)
    return pad_to_frames(b"".join(parts)), onsets


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    s = sorted(xs)
    return s[min(len(s) - 1, math.ceil(p / 100 * len(s)) - 1)]  # nearest-rank


def words(t: str) -> set[str]:
    return set(re.findall(r"[a-z0-9']+", t.lower()))


# ----------------------------------------------------------------------------- results
@dataclass
class Row:
    id: str
    name: str
    status: str  # PASS | FAIL | INFO | SKIP
    measured: str
    threshold: str = ""
    note: str = ""


@dataclass
class StreamRun:
    connect_ms: float
    connected_msg: dict
    events: list = field(default_factory=list)       # (t_recv_monotonic, msg)
    send_times: list = field(default_factory=list)   # monotonic time each frame was sent
    t_commit: float | None = None


def PF(cond: bool) -> str:
    return "PASS" if cond else "FAIL"


# ----------------------------------------------------------------------------- STT driver
async def read_events(s, sink: list) -> None:
    """Append (arrival_time, message). The stamp MUST be taken after the await: a tuple literal evaluates
    left to right, so (time.monotonic(), await s.recv()) stamps the moment we STARTED waiting, i.e. the previous arrival."""
    try:
        while True:
            msg = await s.recv()
            sink.append((time.monotonic(), msg))
    except Exception:
        pass  # socket closed


async def stt_run(o, pcm: bytes, *, session_id: str, expect_transcripts: int, commit_after: bool = False,
                  grace_s: float = 5.0, commit_at: int | None = None) -> StreamRun:
    s = GnaniSTTStream(o.stt_url, stt_headers(o.api_key, session_id=session_id, language=o.language,
                                              silence_ms=o.silence_ms))
    t = time.monotonic()
    msg = await s.open()
    run = StreamRun((time.monotonic() - t) * 1000, msg)

    rt = asyncio.create_task(read_events(s, run.events))
    t0 = time.monotonic()
    for i in range(len(pcm) // FRAME_BYTES):
        delay = t0 + i * FRAME_MS / 1000 * o.pace - time.monotonic()  # absolute schedule, see module docstring
        if delay > 0:
            await asyncio.sleep(delay)
        run.send_times.append(time.monotonic())
        await s.send_frame(pcm[i * FRAME_BYTES : (i + 1) * FRAME_BYTES])
        if commit_at is not None and i == commit_at:
            run.t_commit = time.monotonic()
            await s.commit()
    if commit_after:
        run.t_commit = time.monotonic()
        await s.commit()
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline and sum(m.get("type") == "transcript" for _, m in run.events) < expect_transcripts:
        await asyncio.sleep(0.02)
    await s.close()
    rt.cancel()
    return run


# ----------------------------------------------------------------------------- the checkpoint
async def run_checkpoint(o) -> list[Row]:
    rows: list[Row] = []

    # ---------------- TTS: T1, T2, T3, G2
    tts = GnaniTTS(o.api_key, voice=o.voice, url=o.tts_url, language=o.language)
    try:
        open_ms = await tts.open()
    except Exception as e:
        rows.append(Row("T1", "TTS connect + synthesise one sentence", "FAIL", f"connect failed: {e!r}", "start, >=1 audio, complete"))
        return rows
    results, errors = [], []
    for i in range(o.n):
        try:
            results.append(await tts.synth(SENTENCES[i % len(SENTENCES)]))
        except GnaniError as e:
            errors.append(str(e))
            break
    if errors:
        hint = " Voice must belong to model timbre-v3.0: check the Voice Catalog and pass --voice." if "voice" in errors[0].lower() else ""
        rows.append(Row("T1", "TTS synthesise", "FAIL", errors[0], "start, >=1 audio, complete", hint.strip()))
        await tts.close()
        return rows
    no_audio = [i for i, r in enumerate(results) if r.n_chunks == 0 or r.first_chunk_ms < 0]
    # first_chunk_ms == -1 means "no audio arrived": it must never be averaged into latency stats
    first = [r.first_chunk_ms for r in results if r.first_chunk_ms >= 0]
    framed = all(r.messages[:1] == ["start"] and r.messages[-1] == "complete" for r in results)
    rows.append(Row("T1", "TTS: one sentence -> start, audio, complete", PF(framed and not no_audio),
                    f"{len(results) - len(no_audio)}/{len(results)} requests returned audio; socket open {open_ms:.0f} ms",
                    "every request: start, >=1 audio, complete",
                    f"NO AUDIO at request index {no_audio}; first empty response shape: {results[no_audio[0]].trace}" if no_audio else ""))
    rows.append(Row("T1d", "TTS per-request chunks/bytes (diagnostic)", "INFO",
                    " ".join(f"{i}:{r.n_chunks}ch/{len(r.pcm)}B" for i, r in enumerate(results)), "",
                    "index:chunks/bytes. Early-ok-then-empty = throttling; empty on repeated text = caching; empty after the first = socket reuse."))
    si = next((i for i, r in enumerate(results) if r.pcm), 0)
    sample = results[si].pcm
    chars = len(SENTENCES[si % len(SENTENCES)])
    dur_s = len(sample) / (SAMPLE_RATE * 2)
    headerless = not sample.startswith(b"RIFF")
    rows.append(Row("T2", "TTS: 16 kHz headerless PCM, audible",
                    PF(headerless and len(sample) % 2 == 0 and rms(sample) > 200),
                    f"{dur_s:.1f} s audio for {chars} chars, rms {rms(sample):.0f}, RIFF header: {not headerless}",
                    "no RIFF header, rms > 200",
                    "Blueprint said container 'pcm'; docs say container 'raw'. Default 'wav' would put a 44-byte header in chunk 1."))
    rows.append(Row("T3", f"TTS: {len(results)} sequential requests on ONE socket", PF(len(results) == o.n), f"{len(results)}/{o.n}", "all ok"))
    if first:
        rows.append(Row("G2", "TTS first-chunk latency", PF(pct(first, 50) <= 350),
                        f"p50 {pct(first, 50):.0f} ms, p95 {pct(first, 95):.0f} ms, max {max(first):.0f} ms (n={len(first)} of {len(results)} with audio)",
                        "p50 <= 350 ms (assumption)", "p95 target 700 ms: " + PF(pct(first, 95) <= 700)))
    else:
        rows.append(Row("G2", "TTS first-chunk latency", "FAIL", "no request returned audio", "p50 <= 350 ms (assumption)"))

    # T4: close mid-stream (the only documented cancel) and measure time to a fresh ready socket
    reopen, t4_empty = [], 0
    for _ in range(5):
        t = GnaniTTS(o.api_key, voice=o.voice, url=o.tts_url, language=o.language)
        await t.open()
        await t.ws.send(__import__("json").dumps(t._request(SENTENCES[6])))
        got_audio = False
        while True:  # wait for first audio, then cut
            m = __import__("json").loads(await asyncio.wait_for(t.ws.recv(), 10))
            if m.get("type") == "audio" and (m.get("data") or {}).get("audio"):
                got_audio = True
                break
            if m.get("type") == "complete":  # empty response: nothing to cut, do not wait for audio that never comes
                break
            if m.get("type") == "error":
                raise GnaniError(m.get("message"))
        t4_empty += 0 if got_audio else 1
        await t.close()
        t2 = GnaniTTS(o.api_key, voice=o.voice, url=o.tts_url, language=o.language)
        reopen.append(await t2.open())
        await t2.close()
    rows.append(Row("T4", "TTS: close mid-stream, reopen fresh socket", PF(pct(reopen, 95) <= 300 and not t4_empty),
                    f"p95 {pct(reopen, 95):.0f} ms, max {max(reopen):.0f} ms (n=5), {t4_empty} had no audio to cut", "p95 <= 300 ms (assumption)",
                    "No cancel message exists; this is the barge-in cost. If it fails, keep a warm spare socket."))

    # T5: concurrency probe (optional, burns quota)
    if o.probe_tts_concurrency:
        socks, ok, first_err = [], 0, ""
        async def one(i):
            nonlocal ok, first_err
            t = GnaniTTS(o.api_key, voice=o.voice, url=o.tts_url, language=o.language)
            try:
                await t.open()
                await t.synth("Concurrency check.")
                ok += 1
                socks.append(t)
            except Exception as e:  # noqa: BLE001
                first_err = first_err or repr(e)[:120]
        await asyncio.gather(*[one(i) for i in range(o.probe_tts_concurrency)])
        for t in socks:
            await t.close()
        rows.append(Row("T5", "TTS concurrent connections", "INFO", f"{ok}/{o.probe_tts_concurrency} served", "docs: 20, plan dependent", first_err))
    else:
        rows.append(Row("T5", "TTS concurrent connections", "SKIP", "not probed", "docs: 20", "--probe-tts-concurrency 25"))

    # ---------------- STT
    if o.skip_stt:
        rows.append(Row("S1-S4", "STT tests", "SKIP", "--skip-stt"))
        await tts.close()
        return rows

    utts = []
    for text in UTTERANCES:
        r = await tts.synth(text)
        pcm = trim_silence(r.pcm)
        if not pcm:
            rows.append(Row("S2", "STT loopback input", "FAIL",
                            f"TTS returned no usable speech for {text[:30]!r}: {r.n_chunks} chunks, {len(r.pcm)} bytes",
                            "speech audio", f"response shape: {r.trace}"))
            await tts.close()
            return rows
        utts.append(pcm)
    long_gap = o.silence_ms + 600  # comfortably longer than x-min-silence-ms so VAD must split
    stream, onsets = build_stream(utts, long_gap)

    try:
        run = await stt_run(o, stream, session_id="checkpoint-s3", expect_transcripts=len(utts))
    except Exception as e:  # noqa: BLE001
        rows.append(Row("S1", "STT connect with header auth", "FAIL", repr(e)[:200], "'connected' < 1 s"))
        await tts.close()
        return rows

    rows.append(Row("S1", "STT connect with header auth", PF(run.connect_ms < 1000 and run.connected_msg.get("type") == "connected"),
                    f"connected in {run.connect_ms:.0f} ms; config {run.connected_msg.get('config')}", "< 1000 ms"))
    ev = run.events
    errs = [m for _, m in ev if m.get("type") == "error"]
    starts = [t for t, m in ev if m.get("type") == "speech_start"]
    procs = [t for t, m in ev if m.get("type") == "processing"]
    trans = [(t, m) for t, m in ev if m.get("type") == "transcript"]
    got = " ".join(m.get("text", "") for _, m in trans)
    want = " ".join(UTTERANCES)
    overlap = len(words(got) & words(want)) / max(1, len(words(want)))
    rows.append(Row("S2", "STT: real-time PCM -> transcript, no error", PF(bool(trans) and not errs),
                    f"{len(trans)} transcripts, {len(errs)} errors, word overlap {overlap:.0%} (loopback, INFO only)",
                    ">=1 transcript, 0 errors", (errs[0].get("message", "") if errs else "")))
    rows.append(Row("S3", f"STT: VAD splits {len(utts)} utterances separated by {long_gap} ms", PF(len(starts) == len(utts) and len(trans) == len(utts)),
                    f"{len(starts)} speech_start, {len(procs)} processing, {len(trans)} transcript",
                    f"{len(utts)} / {len(utts)}"))

    # G1: end of speech -> transcript, on OUR clock. (The server sent no `processing` message in the field run, n=0.)
    # Includes x-min-silence-ms, because the server only closes a segment after that much silence.
    ends = [onsets[k] + len(utts[k]) // 2 for k in range(len(utts))]
    g1 = []
    for k in range(min(len(trans), len(ends))):
        fe = min(ends[k] // (FRAME_BYTES // 2), len(run.send_times) - 1)
        g1.append((trans[k][0] - run.send_times[fe]) * 1000)
    server_lat = [m.get("latency") for _, m in trans if isinstance(m.get("latency"), (int, float))]
    lim = o.silence_ms + 700
    rows.append(Row("G1", "STT: last speech frame sent -> transcript received", PF(bool(g1) and pct(g1, 95) <= lim),
                    f"p50 {pct(g1, 50):.0f} ms, p95 {pct(g1, 95):.0f} ms (n={len(g1)}); server-reported latency {server_lat}",
                    f"p95 <= {lim} ms (= x-min-silence-ms {o.silence_ms} + 700 assumed)",
                    "This is the end-of-turn cost the engine pays on every answer. Includes your network RTT to Gnani."))

    # G3: speech_start latency vs true onset (we know exactly which frame carries the first speech sample)
    g3 = []
    for k in range(min(len(starts), len(onsets))):
        fi = onsets[k] // (FRAME_BYTES // 2)
        if fi < len(run.send_times):
            g3.append((starts[k] - run.send_times[fi]) * 1000)
    rows.append(Row("G3", "STT: `speech_start` latency from true onset", PF(bool(g3) and pct(g3, 95) <= 250),
                    f"p50 {pct(g3, 50):.0f} ms, p95 {pct(g3, 95):.0f} ms (n={len(g3)})", "p95 <= 250 ms (assumption)",
                    "Drives barge-in (NFR-2 needs <= 300 ms total). If it fails, add our own Silero VAD for barge-in only."))

    t0r = run.send_times[0]
    rows.append(Row("S3t", "STT raw timeline vs truth (ms after first frame)", "INFO",
                    "events: " + " ".join(f"{(t - t0r) * 1000:.0f}:{m.get('type')}" for t, m in ev
                                          if m.get("type") in ("speech_start", "processing", "transcript")),
                    "", "truth: " + " ".join(f"u{k} onset {onsets[k] * 1000 // 16000} end {ends[k] * 1000 // 16000}" for k in range(len(utts)))))

    def _sent_ms(rr, t):
        return sum(1 for x in rr.send_times if x <= t) * FRAME_MS

    def _desc(rr, k, t, m):
        return (f"#{k} at {(t - rr.send_times[0]) * 1000:.0f}ms, audio sent so far {_sent_ms(rr, t)}ms, covers {m.get('audio_duration_ms')}ms, "
                f"is_final={m.get('is_final')} cut={m.get('cut_reason')} prefetched={m.get('prefetched')} seg={m.get('segment_index')} "
                f"latency={m.get('latency')} text={m.get('text', '')!r}")
    rows.append(Row("S3x", "STT every transcript, in full", "INFO", " || ".join(_desc(run, k, t, m) for k, (t, m) in enumerate(trans)), "",
                    "expected: " + " || ".join(UTTERANCES)))

    keys = sorted({k for _, m in trans for k in m})
    rows.append(Row("S6", "STT transcript payload fields", "INFO", ", ".join(keys), "",
                    "Docs list NO confidence and NO absolute timestamps; only audio_duration_ms. Use our own audio clock for start_ms/end_ms "
                    "and drop the 'confidence < 0.5' unclear-speech rule (use empty/short transcript vs speech duration instead)."))

    # S4: commit forces transcription mid-speech
    s4_pcm = pad_to_frames(silence(300) + utts[0])  # no trailing silence: VAD cannot close the segment itself
    r4 = await stt_run(o, s4_pcm, session_id="checkpoint-s4", expect_transcripts=1, commit_after=True, grace_s=3.0)
    t4 = [t for t, m in r4.events if m.get("type") == "transcript" and r4.t_commit and t >= r4.t_commit]
    rows.append(Row("S4", "STT: `commit` forces transcript", PF(bool(t4) and (t4[0] - r4.t_commit) * 1000 <= 1000),
                    f"{(t4[0] - r4.t_commit) * 1000:.0f} ms after commit" if t4 else "no transcript after commit", "<= 1000 ms",
                    "Use commit when pausing for a dropped connection so the partial answer is kept."))
    r4t = r4.send_times[0] if r4.send_times else 0.0
    rows.append(Row("S4t", "S4 raw events (ms after first frame)", "INFO",
                    " ".join(f"{(t - r4t) * 1000:.0f}:{m.get('type')}" + (f"({m.get('text', '')[:14]!r})" if m.get("type") == "transcript" else "")
                             for t, m in r4.events) + f" | commit sent at {((r4.t_commit - r4t) * 1000) if r4.t_commit else -1:.0f}",
                    "", f"audio sent: {len(r4.send_times)} frames = {len(r4.send_times) * 32} ms"))
    rows.append(Row("S4x", "S4 every transcript, in full", "INFO",
                    " || ".join(_desc(r4, k, t, m) for k, (t, m) in enumerate((t, m) for t, m in r4.events if m.get("type") == "transcript")),
                    "", "expected: " + UTTERANCES[0]))
    # S4b: commit in the MIDDLE of speech while audio keeps flowing: a transcript must arrive before the speech ends
    s4b_pcm = pad_to_frames(silence(300) + utts[0] + silence(200))
    cf = (len(silence(300)) + int(len(utts[0]) * 0.6)) // FRAME_BYTES
    r4b = await stt_run(o, s4b_pcm, session_id="checkpoint-s4b", expect_transcripts=1, commit_at=cf, grace_s=3.0)
    b0 = r4b.send_times[0] if r4b.send_times else 0.0
    t4b = [t for t, m in r4b.events if m.get("type") == "transcript" and r4b.t_commit and t >= r4b.t_commit]
    rows.append(Row("S4b", "STT: `commit` in the middle of speech", PF(bool(t4b) and (t4b[0] - r4b.t_commit) * 1000 <= 1000),
                    f"{(t4b[0] - r4b.t_commit) * 1000:.0f} ms after commit" if t4b else "no transcript after commit", "<= 1000 ms",
                    "events: " + " ".join(f"{(t - b0) * 1000:.0f}:{m.get('type')}" for t, m in r4b.events) +
                    f" | commit at {((r4b.t_commit - b0) * 1000) if r4b.t_commit else -1:.0f}, speech ends ~{(len(silence(300)) + len(utts[0])) // 32}"))

    rows.append(Row("S5", "STT 15-minute cap + rotation", "SKIP", "needs a 14-minute run", "no lost words across rotation",
                    "Docs confirm: close 1001 after an error message at 15:00. Rotate during agent speech at ~14:00."))
    rows.append(Row("S7", "STT update_settings for keyterms/previous_text", "INFO", "NOT possible (docs)", "",
                    "Docs: keyterms/previous_text are fixed for the connection; update_settings only changes substitution, bias(v2.5), language_code, format, itn. "
                    "Set keyterms at socket open; rotate the socket at a question boundary to change them."))

    if o.probe_stt_concurrency:
        ok, first_err, socks = 0, "", []
        async def one(i):
            nonlocal ok, first_err
            s = GnaniSTTStream(o.stt_url, stt_headers(o.api_key, session_id=f"checkpoint-s8-{i}", language=o.language))
            try:
                await s.open()
                try:  # a cap violation arrives as an `error` message right after connect
                    m = await s.recv(0.8)
                    if m.get("type") == "error":
                        first_err = first_err or m.get("message", "")[:120]
                        await s.close()
                        return
                except asyncio.TimeoutError:
                    pass
                ok += 1
                socks.append(s)
            except Exception as e:  # noqa: BLE001
                first_err = first_err or repr(e)[:120]
        await asyncio.gather(*[one(i) for i in range(o.probe_stt_concurrency)])
        for s in socks:
            await s.close()
        rows.append(Row("S8", "STT concurrent sessions", "INFO", f"{ok}/{o.probe_stt_concurrency} accepted", "plan dependent", first_err))
    else:
        rows.append(Row("S8", "STT concurrent sessions", "SKIP", "not probed", "plan dependent", "--probe-stt-concurrency 25"))

    await tts.close()
    return rows


# ----------------------------------------------------------------------------- report
async def diagnose_tts(o) -> list[Row]:
    """Which hypothesis explains empty TTS responses? Four small experiments (~25 short requests)."""
    texts = SENTENCES[:6]

    async def experiment(fresh_socket: bool, seq: list[str], delay_s: float = 0.0):
        out, first_bad, shared = [], None, None
        for i, text in enumerate(seq):
            t = shared
            if t is None:
                t = GnaniTTS(o.api_key, voice=o.voice, url=o.tts_url, language=o.language)
                await t.open()
                if not fresh_socket:
                    shared = t
            try:
                r = await t.synth(text, timeout=10)
                out.append(f"{i}:{r.n_chunks}ch/{len(r.pcm)}B/{max(r.first_chunk_ms, -1):.0f}ms")
                if r.n_chunks == 0 and first_bad is None:
                    first_bad = r.trace
            except Exception as e:  # noqa: BLE001
                out.append(f"{i}:ERR {type(e).__name__} {str(e)[:40]}")
            if fresh_socket:
                await t.close()
            if delay_s:
                await asyncio.sleep(delay_s)
        if shared:
            await shared.close()
        return " ".join(out), first_bad

    rows: list[Row] = []
    plan = [
        ("D1", "fresh socket per request, 6 distinct sentences", True, texts, 0.0),
        ("D2", "ONE socket, 6 distinct sentences back-to-back", False, texts, 0.0),
        ("D3", "ONE socket, the SAME sentence x4", False, [texts[0]] * 4, 0.0),
        ("D4", "ONE socket, 6 distinct sentences with a pause between", False, texts, o.diag_delay),
    ]
    for rid, name, fresh, seq, delay in plan:
        shape, bad = await experiment(fresh, seq, delay)
        rows.append(Row(rid, name, "INFO", shape, "", f"first empty response shape: {bad}" if bad else ""))
    # D5: ONE socket, 4 requests; after each, keep reading for 1.5 s of silence and log EVERY message (type, request_id, audio size)
    import json as _json
    log, total_idle = [], 1.5
    t5 = GnaniTTS(o.api_key, voice=o.voice, url=o.tts_url, language=o.language)
    await t5.open()
    try:
        for i, text in enumerate(texts[:4]):
            await t5.ws.send(_json.dumps(t5._request(text)))
            got_complete = False
            while True:
                try:
                    m = _json.loads(await asyncio.wait_for(t5.ws.recv(), 10 if not got_complete else total_idle))
                except asyncio.TimeoutError:
                    break
                d = m.get("data") if isinstance(m.get("data"), dict) else {}
                ty = m.get("type")
                if ty == "audio":
                    if not log or not log[-1].startswith(f"r{i}:audio"):
                        log.append(f"r{i}:audio")
                    log[-1] += "."
                else:
                    log.append(f"r{i}:{ty}[{str(m.get('request_id'))[-6:]}]")
                if ty == "complete":
                    got_complete = True
                if ty == "error":
                    break
    except Exception as e:  # noqa: BLE001
        log.append(f"ERR {type(e).__name__} {str(e)[:40]}")
    finally:
        await t5.close()
    rows.append(Row("D5", "ONE socket, 4 requests, drain 1.5 s after each, log every message", "INFO", " | ".join(log), "",
                    "Each dot = one audio chunk. Two complete[...] lines in one r<i> group (or a complete with a different id after audio) = stray extra message."))
    rows.append(Row("D0", "How to read D1-D4", "INFO", "index:chunks/bytes/first-chunk-ms", "",
                    "D1 ok + D2 bad = socket-reuse problem. D3 bad = same-text caching. D4 ok but D2 bad = burst throttling. "
                    "All bad = voice/language/account issue (try another --voice)."))
    return rows


def verdict(rows: list[Row]) -> str:
    by = {r.id: r for r in rows}
    hard = [i for i in ("S1", "S2", "S3", "T1", "T2") if i in by and by[i].status == "FAIL"]
    soft = [r.id for r in rows if r.status == "FAIL" and r.id not in hard]
    if "D0" in by:
        return "**DIAGNOSTIC RUN, no go/no-go verdict.** Read rows D1-D5."
    t1 = by.get("T1")
    if hard and t1 and "NO AUDIO" in t1.note and set(hard) <= {"S2", "T1", "T2"}:
        return ("**INCONCLUSIVE.** TTS returned empty audio for some requests, so STT could not be fully tested. "
                "This is not yet evidence against Gnani: run with --diagnose-tts and read rows D1-D4.")
    if hard:
        return f"**NO-GO on Gnani as primary** (hard fails: {', '.join(hard)}). Build the Sarvam adapter first (task 18 moves to P0)."
    if soft:
        return f"**GO WITH RISK.** Protocol works; latency/assumption misses: {', '.join(soft)}. Apply the mitigation named in each row's note."
    return "**GO.** Protocol works and every latency assumption in the blueprint held."


def render(rows: list[Row], o) -> str:
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    out = [
        "# Provider validation (Day-1 Gnani checkpoint)", "",
        f"- Run: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}  |  host: {platform.node()}  |  python {platform.python_version()}  |  websockets {websockets.__version__}",
        f"- STT `{o.stt_url}`  |  TTS `{o.tts_url}`  |  voice `{o.voice}`  |  lang `{o.language}`  |  x-min-silence-ms `{o.silence_ms}`  |  pace `{o.pace}`",
        "- Accuracy is NOT measured here (clean synthetic loopback).", "",
        verdict(rows), "",
        "| ID | Test | Result | Measured | Threshold | Note |", "|---|---|---|---|---|---|",
    ]
    for r in rows:
        out.append(f"| {r.id} | {esc(r.name)} | **{r.status}** | {esc(r.measured)} | {esc(r.threshold)} | {esc(r.note)} |")
    return "\n".join(out) + "\n"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api-key", default=os.environ.get("GNANI_API_KEY", ""))
    p.add_argument("--voice", default=os.environ.get("GNANI_VOICE", "Shivani"), help="must belong to timbre-v3.0 (see Voice Catalog)")
    p.add_argument("--language", default="en-IN")
    p.add_argument("--stt-url", default=os.environ.get("GNANI_STT_URL", STT_URL))
    p.add_argument("--tts-url", default=os.environ.get("GNANI_TTS_URL", TTS_URL))
    p.add_argument("--n", type=int, default=20, help="sentences for the TTS latency test (blueprint: 50)")
    p.add_argument("--silence-ms", type=int, default=600)
    p.add_argument("--pace", type=float, default=1.0, help="1.0 = real time. <1 ONLY for the offline fake-server test")
    p.add_argument("--probe-tts-concurrency", type=int, default=0)
    p.add_argument("--probe-stt-concurrency", type=int, default=0)
    p.add_argument("--skip-stt", action="store_true")
    p.add_argument("--diagnose-tts", action="store_true", help="run 4 small experiments to explain empty TTS responses, then exit")
    p.add_argument("--diag-delay", type=float, default=1.0, help="pause (s) between requests in experiment D4")
    p.add_argument("--out", default="provider-validation.md")
    return p


def main(argv: list[str] | None = None) -> int:
    o = build_parser().parse_args(argv)
    if not o.api_key:
        print("Set GNANI_API_KEY (or --api-key).", file=sys.stderr)
        return 2
    rows = asyncio.run(diagnose_tts(o) if o.diagnose_tts else run_checkpoint(o))
    md = render(rows, o)
    Path(o.out).parent.mkdir(parents=True, exist_ok=True)
    Path(o.out).write_text(md, encoding="utf-8")
    print(md)
    print(f"written: {o.out}")
    return 1 if any(r.status == "FAIL" for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
