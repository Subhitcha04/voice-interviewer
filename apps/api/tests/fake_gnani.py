"""Offline fake of the Gnani STT + TTS websockets, implementing ONLY what the docs say.

Purpose: prove OUR client/checkpoint code is correct against the documented protocol (header auth,
1024-byte frames, speech_start/processing/transcript, commit, start/audio/complete, close-to-cancel).
It proves nothing about the real service's latency or VAD quality.
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
from array import array
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import serve

# Test knob: the REAL Prisma server sent NO `processing` message in the field run (PROVIDER_FACTS,
# G1 note, n=0). Set False to make the fake mirror that and prove G1 is computed without it.
STT_SEND_PROCESSING = True

# S1 per-connection fault-injection knobs, passed in the WS URL query string (test-only; real Gnani
# URLs carry no query). One-shot knobs (drop_*, close_1001_*) fire ONLY on the first connection of a
# given `tag`, so a client's reconnect to the same tag succeeds -- that is how "recovers with no lost
# words" is exercised. `reset_knobs()` clears the per-tag connection counter between tests.
_CONN_COUNT: dict[str, int] = {}


def reset_knobs() -> None:
    _CONN_COUNT.clear()


def _query(path: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(path).query).items()}


def _nth_connection(tag: str) -> int:
    _CONN_COUNT[tag] = _CONN_COUNT.get(tag, 0) + 1
    return _CONN_COUNT[tag]


def _rms(frame: bytes) -> float:
    a = array("h")
    a.frombytes(frame)
    return math.sqrt(sum(x * x for x in a) / len(a))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _stt(ws):
    h = ws.request.headers
    if not h.get("x-api-key-id"):
        await ws.close(1008, "missing key")
        return
    q = _query(ws.request.path)
    first = _nth_connection("stt:" + q.get("tag", h.get("x-api-request-id", "")))==1
    open_delay_ms = int(q.get("open_delay_ms", "0"))
    drop_after_frames = int(q.get("drop_after_frames", "0")) if first else 0
    cap_ms = int(q.get("close_1001_after_ms", "0")) if first else 0
    silence_ms = int(h.get("x-min-silence-ms", "500"))
    if open_delay_ms:
        await asyncio.sleep(open_delay_ms / 1000)
    await ws.send(json.dumps({"type": "connected", "timestamp": _now(), "message": "ok",
                              "config": {"sample_rate": int(h.get("x-sample-rate", "16000")), "chunk_size": 512},
                              "request_id": h.get("x-api-request-id")}))
    cap_task = None
    if cap_ms:
        async def _cap():
            await asyncio.sleep(cap_ms / 1000)
            # 15-minute session cap: server emits an error, then closes 1001 (PROVIDER_FACTS).
            try:
                await ws.send(json.dumps({"type": "error", "message": "session limit reached"}))
                await ws.close(1001, "session limit")
            except Exception:
                pass
        cap_task = asyncio.create_task(_cap())
    in_speech, silent_ms, speech_ms, utt, seg, frames = False, 0, 0, 0, 0, 0

    async def flush(cut_reason: str | None = None):
        # commit yields cut_reason="flush" (PROVIDER_FACTS / docs/ENGINEERING_RULES.md pitfall 4); VAD close leaves it unset.
        nonlocal in_speech, silent_ms, speech_ms, seg
        if STT_SEND_PROCESSING:
            await ws.send(json.dumps({"type": "processing", "timestamp": _now()}))
            await asyncio.sleep(0.01)
        seg += 1
        msg = {
            "type": "transcript", "timestamp": _now(), "text": f"segment {seg} hello interview payment retry database",
            "audio_duration_ms": speech_ms, "segment_id": f"{h.get('x-api-request-id')}-seg-{seg}",
            "segment_index": seg, "latency": 10, "utterance_id": f"u{utt}", "is_final": True,
        }
        if cut_reason is not None:
            msg["cut_reason"] = cut_reason
        await ws.send(json.dumps(msg))
        in_speech, silent_ms, speech_ms = False, 0, 0

    try:
        async for msg in ws:
            if isinstance(msg, bytes):
                if len(msg) != 1024:  # docs: every frame must be exactly 1,024 bytes
                    await ws.send(json.dumps({"type": "error", "message": f"bad frame size {len(msg)}"}))
                    continue
                frames += 1
                if drop_after_frames and frames >= drop_after_frames:
                    await ws.close(1011, "injected drop")  # mid-stream drop
                    break
                loud = _rms(msg) > 500
                if loud:
                    if not in_speech:
                        utt += 1
                        in_speech = True
                        await ws.send(json.dumps({"type": "speech_start", "timestamp": _now(), "utterance_id": f"u{utt}"}))
                    silent_ms = 0
                    speech_ms += 32
                elif in_speech:
                    silent_ms += 32
                    if silent_ms >= silence_ms:
                        await flush()
            else:
                d = json.loads(msg)
                if d.get("type") == "commit" and in_speech:
                    await flush(cut_reason="flush")  # VAD restarts after; mirrors measured behaviour
    except Exception:
        pass
    finally:
        if cap_task:
            cap_task.cancel()


def _tts_pcm(text: str) -> bytes:
    """Deterministic 'audio' whose byte length depends ONLY on len(text)//20, so equal buckets give
    byte-identical PCM. Tests use distinct buckets to make a one-response-behind shift detectable."""
    n = 16000 * 2 * max(1, len(text) // 20) // 10  # ~100 ms per 20 chars
    tone = array("h", (int(9000 * math.sin(2 * math.pi * 220 * i / 16000)) for i in range(n // 2)))
    return b"\x00\x00" * 3200 + tone.tobytes()  # 200 ms leading silence, then "speech"


async def _tts(ws):
    if not ws.request.headers.get("X-API-Key-ID"):
        await ws.close(1008, "missing key")
        return
    q = _query(ws.request.path)
    first = _nth_connection("tts:" + q.get("tag", "")) == 1 if q.get("tag") else True
    open_delay_ms = int(q.get("open_delay_ms", "0"))
    chunk_delay_ms = int(q.get("chunk_delay_ms", "10"))
    drop_after_chunks = int(q.get("drop_after_chunks", "0")) if first else 0
    cap_ms = int(q.get("close_1001_after_ms", "0")) if first else 0
    if open_delay_ms:
        await asyncio.sleep(open_delay_ms / 1000)
    cap_task = None
    if cap_ms:
        async def _cap():
            await asyncio.sleep(cap_ms / 1000)
            try:
                await ws.close(1001, "session limit")
            except Exception:
                pass
        cap_task = asyncio.create_task(_cap())
    try:
        async for msg in ws:
            req = json.loads(msg)
            voice = req.get("voice")
            if voice == "BadVoice":
                await ws.send(json.dumps({"type": "error", "message": "voice does not belong to model"}))
                continue
            cfg = req.get("audio_config", {})
            assert cfg.get("container") == "raw", "client must request container=raw"
            silent = voice == "SilentVoice"          # start + both completes, no audio
            single = voice == "SingleComplete"        # omit the trailing complete
            await ws.send(json.dumps({"type": "start", "message": "Streaming started", "request_id": "req_fake"}))
            last = 0
            if not silent:
                pcm = _tts_pcm(req["text"])
                parts = [pcm[i : i + 6400] for i in range(0, len(pcm), 6400)]
                for k, p in enumerate(parts, 1):
                    if drop_after_chunks and k > drop_after_chunks:
                        await ws.close(1011, "injected drop")  # drop mid-synthesis
                        return
                    await asyncio.sleep(chunk_delay_ms / 1000)
                    await ws.send(json.dumps({"type": "audio", "data": {"chunk_index": k, "audio": base64.b64encode(p).decode(), "is_final": False}}))
                last = len(parts)
            # Measured 2026-12-18: Gnani TTS sends TWO `complete` per request. First carries is_final and
            # NO request_id; the trailer carries request_id and must be drained or the next request reads it.
            await ws.send(json.dumps({"type": "complete", "data": {"chunk_index": last + 1, "audio": "", "is_final": True}}))
            if not single:
                await ws.send(json.dumps({"type": "complete", "message": "Streaming completed", "request_id": "req_fake"}))
    except Exception:
        pass
    finally:
        if cap_task:
            cap_task.cancel()


async def _route(ws):
    path = urlsplit(ws.request.path).path  # ignore the test-only query string
    if path.endswith("/stt/v3/stream"):
        await _stt(ws)
    elif path.endswith("/api/v1/tts"):
        await _tts(ws)
    else:
        await ws.close(1008, "unknown path")


def start(host: str = "127.0.0.1", port: int = 0):
    return serve(_route, host, port, max_size=2**22)
