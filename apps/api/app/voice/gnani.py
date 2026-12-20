"""Gnani Prisma STT + Timbre TTS clients, written against the official docs (checked 18 Dec 2026):
  STT https://docs.gnani.ai/api/STT/stt-websocket     TTS https://docs.gnani.ai/api/TTS/tts-websocket

These are the SAME classes the production Media Relay / TTS Pool will use, so the Day-1
checkpoint validates real code, not a throwaway script.

Facts that differ from the blueprint's first draft (docs are the source of truth):
  * STT config is HTTP HEADERS on the upgrade request (language_code, model, format,
    x-min-silence-ms ...). There is no query string and no config message.
  * update_settings can NOT change keyterms / previous_text (v3.0: "fixed for the connection").
  * TTS headerless PCM is  audio_config.container = "raw"  (NOT "pcm"). The default container is
    "wav": the first chunk then starts with a 44-byte RIFF header that would play as a click.
  * transcript carries audio_duration_ms, latency, segment_id, utterance_id. No confidence.
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any

from websockets.asyncio.client import ClientConnection, connect

STT_URL = "wss://api.vachana.ai/stt/v3/stream"
TTS_URL = "wss://api.vachana.ai/api/v1/tts"
FRAME_BYTES = 1024          # exactly 512 samples @16 kHz: the server requires this size on EVERY frame
SAMPLE_RATE = 16000
FRAME_MS = 32


class GnaniError(Exception):
    pass


def stt_headers(
    api_key: str,
    *,
    session_id: str,
    language: str = "en-IN",
    model: str = "prisma-v3.0",
    fmt: str = "transcribe",
    silence_ms: int = 600,
    min_speech_ms: int = 200,
    idle_timeout_s: int = 300,
    keyterms: list[str] | None = None,
) -> dict[str, str]:
    h = {
        "x-api-key-id": api_key,
        "language_code": language,
        "model": model,
        "format": fmt,
        "x-sample-rate": str(SAMPLE_RATE),
        "x-min-silence-ms": str(silence_ms),
        "x-min-speech-ms": str(min_speech_ms),
        "x-idle-timeout-sec": str(idle_timeout_s),
        "x-api-request-id": session_id,
    }
    if keyterms:
        # UNVERIFIED: docs say "keyterms (max 200)" but not the header encoding. Comma-joined is a
        # guess; test it on Day 1 before relying on it.
        h["keyterms"] = ",".join(keyterms[:200])
    return h


class GnaniSTTStream:
    """One socket per live interview. Max 15 min per socket (server closes with 1001)."""

    def __init__(self, url: str, headers: dict[str, str]):
        self.url, self.headers = url, headers
        self.ws: ClientConnection | None = None
        self.connected_msg: dict | None = None

    async def open(self, timeout: float = 10.0) -> dict:
        # ping_interval=None: keepalive is the audio itself (a frame every 32 ms) and the server's
        # idle timer. Library pings would add a way to be killed by a server that ignores them.
        self.ws = await connect(self.url, additional_headers=self.headers, open_timeout=timeout,
                                ping_interval=None, max_size=2**20)
        msg = await self.recv(timeout)
        if msg.get("type") != "connected":
            raise GnaniError(f"expected 'connected', got {msg}")
        self.connected_msg = msg
        return msg

    async def send_frame(self, frame: bytes) -> None:
        if len(frame) != FRAME_BYTES:
            raise ValueError(f"STT frames must be exactly {FRAME_BYTES} bytes, got {len(frame)}")
        assert self.ws
        await self.ws.send(frame)

    async def commit(self) -> None:
        assert self.ws
        await self.ws.send(json.dumps({"type": "commit"}))

    async def recv(self, timeout: float | None = None) -> dict:
        assert self.ws
        raw = await asyncio.wait_for(self.ws.recv(), timeout)
        return json.loads(raw)

    async def close(self) -> None:
        if self.ws:
            await self.ws.close()


@dataclass
class SynthResult:
    pcm: bytes
    first_chunk_ms: float        # request sent -> first NON-EMPTY audio chunk
    total_ms: float
    n_chunks: int
    request_id: str | None = None
    messages: list[str] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)  # compact SHAPES of the first messages (never the audio)


COMPLETE_GRACE_S = 0.5  # how long to wait for the trailing `complete` after the first one


class GnaniTTS:
    """One utterance at a time per socket (docs: send, read until `complete`, then next)."""

    def __init__(self, api_key: str, *, voice: str, url: str = TTS_URL, language: str = "en-IN",
                 model: str = "timbre-v3.0", sample_rate: int = SAMPLE_RATE):
        self.api_key, self.voice, self.url = api_key, voice, url
        self.language, self.model, self.sample_rate = language, model, sample_rate
        self.ws: ClientConnection | None = None

    async def open(self, timeout: float = 10.0) -> float:
        t = time.monotonic()
        self.ws = await connect(self.url, additional_headers={"X-API-Key-ID": self.api_key},
                                open_timeout=timeout, ping_interval=None, max_size=2**22)
        return (time.monotonic() - t) * 1000

    def _request(self, text: str) -> dict[str, Any]:
        if len(text) > 2048:
            raise ValueError("TTS text > 2048 chars; split sentences first")
        return {
            "text": text, "voice": self.voice, "model": self.model, "language": self.language,
            "audio_config": {"sample_rate": self.sample_rate, "container": "raw", "encoding": "linear_pcm"},
        }

    async def synth(self, text: str, *, timeout: float = 15.0, on_chunk=None) -> SynthResult:
        assert self.ws
        t0 = time.monotonic()
        await self.ws.send(json.dumps(self._request(text)))
        chunks: list[bytes] = []
        first_ms = -1.0
        request_id = None
        seen: list[str] = []
        trace: list[dict] = []
        first_complete = False
        while True:
            try:
                # Gnani sends TWO `complete` per request (measured 2026-12-18): first with data and no request_id,
                # then a trailer carrying request_id. Stopping at the first leaves the trailer in the socket buffer,
                # which the NEXT synth() would read as its own (empty) answer, one response behind.
                msg = json.loads(await asyncio.wait_for(self.ws.recv(), COMPLETE_GRACE_S if first_complete else timeout))
            except asyncio.TimeoutError:
                if first_complete:
                    break  # server sent a single complete: accept it after the grace period
                raise
            t = msg.get("type")
            seen.append(t)
            d = msg.get("data") if isinstance(msg.get("data"), dict) else {}
            if len(trace) < 12:
                trace.append({"type": t, "keys": sorted(msg), "data_keys": sorted(d),
                              "audio_len": len(d.get("audio") or ""), "is_final": d.get("is_final")})
            if t == "start":
                request_id = msg.get("request_id")
            elif t == "audio":
                data = (msg.get("data") or {}).get("audio") or ""
                if data:
                    b = base64.b64decode(data)
                    if first_ms < 0:
                        first_ms = (time.monotonic() - t0) * 1000
                    chunks.append(b)
                    if on_chunk:
                        on_chunk(b)
            elif t == "complete":
                if msg.get("request_id"):
                    break  # the trailer: this request is fully drained
                first_complete = True
            elif t == "error":
                raise GnaniError(msg.get("message", "tts error"))
        return SynthResult(b"".join(chunks), first_ms, (time.monotonic() - t0) * 1000, len(chunks), request_id, seen, trace)

    async def close(self) -> None:
        """The ONLY documented way to stop a synthesis in flight is to close the socket (barge-in)."""
        if self.ws:
            await self.ws.close()
