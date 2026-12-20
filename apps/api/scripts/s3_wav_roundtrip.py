"""S3 GATE: play a WAV into the gateway over a REAL websocket and record the agent's reply as a WAV.

    .\\.venv\\Scripts\\python.exe -m scripts.s3_wav_roundtrip --wav answer.wav --out reply.wav            # offline fake provider
    $env:GNANI_API_KEY="..."; .\\.venv\\Scripts\\python.exe -m scripts.s3_wav_roundtrip --wav answer.wav --out reply.wav --provider gnani

Input must be 16 kHz mono PCM16 WAV (use --tone for a synthetic loud tone with the fake provider).
Uses an in-memory backend and a stub LLM (the real LLM adapter is S5), so the interview is two fixed
questions; what you listen to is the real TTS (with --provider gnani) travelling through the gateway.
Never prints the key. With the fake provider the "voice" is a synthetic tone: that proves plumbing only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import struct
import sys
import time
import wave
from array import array

import uvicorn
import websockets
from fastapi import FastAPI

from app.config import settings
from app.engine.models import TurnJudgment
from app.engine.ports import InterviewConfig, Question
from app.gateway.adapters import GnaniVoice
from app.gateway.backends import MemoryBackend
from app.gateway.protocol import mint_token
from app.gateway.ws import GatewayDeps, router
from app.voice.gnani import GnaniTTS, stt_headers
from app.voice.stt_session import SttSession

SID = "00000000-0000-4000-8000-000000000003"
SECRET = b"gate-s3-local-only-secret-0123456789"
CONFIG = InterviewConfig(
    duration_s=600.0, weights={"a": 0.5, "b": 0.5},
    questions=(Question("qa", "a", "Tell me about a system you designed for scale.", ("scale", "tradeoffs")),
               Question("qb", "b", "How do you debug a slow request in production?", ("tracing", "metrics"))))


class StubLlm:
    async def judge(self, req, *, timeout_ms: float):
        return TurnJudgment(answer_summary="s", on_topic=True, addressed_points=list(req.expected_points), depth=5,
                            candidate_asked_clarification=False, candidate_asked_repeat=False,
                            injection_suspected=False, recommended_action="next_question", probe_target=None,
                            utterance="Thanks, that was clear.")


def read_wav(path: str) -> bytes:
    with wave.open(path, "rb") as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            sys.exit(f"{path}: need 16 kHz mono PCM16, got {w.getframerate()} Hz / {w.getnchannels()} ch / {8 * w.getsampwidth()} bit")
        return w.readframes(w.getnframes())


def tone(seconds: float) -> bytes:
    return array("h", (int(9000 * math.sin(2 * math.pi * 220 * i / 16000)) for i in range(int(16000 * seconds)))).tobytes()


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav")
    ap.add_argument("--tone", action="store_true", help="use a synthetic 3 s tone instead of --wav (fake provider)")
    ap.add_argument("--out", default="reply.wav")
    ap.add_argument("--provider", choices=["fake", "gnani"], default="fake")
    ap.add_argument("--timeout", type=float, default=90.0)
    args = ap.parse_args()
    pcm = tone(3.0) if args.tone else read_wav(args.wav or sys.exit("--wav or --tone required"))

    fake_server = None
    if args.provider == "fake":
        from tests import fake_gnani
        fake_cm = fake_gnani.start()
        fake_server = await fake_cm.__aenter__()
        base = f"ws://127.0.0.1:{fake_server.sockets[0].getsockname()[1]}"
        stt_url, tts_url, key = base + "/stt/v3/stream", base + "/api/v1/tts", "fake"
    else:
        key = os.environ.get("GNANI_API_KEY") or sys.exit("GNANI_API_KEY is not set")
        stt_url, tts_url = settings.gnani_stt_url, settings.gnani_tts_url

    def voice_factory(sid: str) -> GnaniVoice:
        return GnaniVoice(SttSession(stt_url, stt_headers(key, session_id=sid)),
                          lambda: GnaniTTS(key, voice=settings.gnani_voice, url=tts_url))

    app = FastAPI()
    app.include_router(router)
    app.state.gateway = GatewayDeps(backend=MemoryBackend(CONFIG), voice_factory=voice_factory, llm=StubLlm(),
                                    secret=SECRET, owner="gate-s3")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    serve_task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]

    reply = bytearray()
    events: list[str] = []
    closed = None
    t0 = time.monotonic()
    ticket = mint_token(SECRET, SID, ttl_s=30)
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws/sessions/{SID}?ticket={ticket}") as ws:
            await ws.send(json.dumps({"type": "hello", "resume_after_seq": 0, "sample_rate": 16000}))
            agent_ready = asyncio.Event()

            async def reader():
                async for m in ws:
                    if isinstance(m, bytes):
                        reply.extend(m)
                        continue
                    d = json.loads(m)
                    if d["type"] == "event":
                        events.append(d["event"]["type"])
                        if d["event"]["type"] == "AI_RESPONSE_COMPLETED":
                            agent_ready.set()
                    elif d["type"] == "session_completed":
                        events.append("session_completed")

            rtask = asyncio.create_task(reader())
            try:
                try:
                    for _ in range(2):                               # one answer per question
                        await asyncio.wait_for(agent_ready.wait(), args.timeout)
                        agent_ready.clear()
                        chunk = 640                                  # 20 ms of PCM16/16k, paced in real time
                        for i in range(0, len(pcm), chunk):
                            await ws.send(pcm[i:i + chunk])
                            await asyncio.sleep(0.02)
                        for _ in range(60):                          # 1.2 s of silence ends the utterance
                            await ws.send(b"\x00" * chunk)
                            await asyncio.sleep(0.02)
                except websockets.ConnectionClosed:
                    pass                                             # the interview ended while we were still talking
                await asyncio.wait_for(rtask, args.timeout)
            finally:
                rtask.cancel()
                await asyncio.gather(rtask, return_exceptions=True)
            closed = (ws.close_code, ws.close_reason)
    finally:
        server.should_exit = True
        await serve_task
        if fake_server is not None:
            await fake_cm.__aexit__(None, None, None)

    with wave.open(args.out, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(bytes(reply))
    print(f"events: {' > '.join(events)}")
    print(f"closed: {closed}; reply: {len(reply) / 32000:.1f} s of agent audio -> {os.path.abspath(args.out)}; took {time.monotonic() - t0:.1f} s")
    return 0 if events and events[-1] == "session_completed" and reply else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
