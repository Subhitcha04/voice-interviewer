"""S4 dev server: the voice gateway with an in-memory backend and a stub LLM, for the browser page in apps/web.

    .\\.venv\\Scripts\\python.exe -m scripts.dev_gateway                      # offline fake provider (tones, plumbing only)
    $env:GNANI_API_KEY="..."; .\\.venv\\Scripts\\python.exe -m scripts.dev_gateway --provider gnani

DEV ONLY. `GET /dev/ticket` stands in for S7's `GET /sessions/{id}/ws-ticket` and hands a ticket to anyone, so never
expose this server. The real LLM is S5; the interview is two fixed questions. The key is read from the environment
and never printed or logged.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import sys
import uuid
from collections.abc import AsyncIterator

import httpx
import uvicorn
from pydantic import BaseModel, Field
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.gateway.adapters import GnaniVoice
from app.gateway.backends import MemoryBackend
from app.gateway.protocol import mint_token
from app.gateway.ws import GatewayDeps, router
from app.llm.groq_turn import GroqTurnJudge
from app.voice.gnani import GnaniTTS, stt_headers
from app.voice.stt_session import SttSession
from app.engine.ports import InterviewConfig, Question
from scripts.s3_wav_roundtrip import StubLlm

DEV_SECRET = b"dev-gateway-local-only-secret-0123456789"

# S5 GATE config: five anchors so a real interview runs several minutes (the S3 CONFIG has only two
# and ends in about a minute). Dev only; S7 replaces this with a real config loader.
DEV_CONFIG = InterviewConfig(
    duration_s=1500.0,
    weights={"scale": 0.2, "debug": 0.2, "api": 0.2, "data": 0.2, "team": 0.2},
    questions=(
        Question("q_scale", "scale", "Tell me about a system you designed for scale.",
                 ("load estimates", "caching", "horizontal scaling", "tradeoffs")),
        Question("q_debug", "debug", "How do you debug a slow request in production?",
                 ("tracing", "metrics", "logs", "bisecting the cause")),
        Question("q_api", "api", "How would you design an API endpoint for creating payments so retries are safe?",
                 ("idempotency", "pagination", "versioning", "error contract")),
        Question("q_data", "data", "How do you choose between a relational database and a document store?",
                 ("access patterns", "consistency", "schema evolution", "scaling")),
        Question("q_team", "team", "Describe a technical disagreement with a teammate and how you resolved it.",
                 ("listening", "evidence", "compromise", "outcome")),
    ),
)
WEB_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"]


class FeedbackIn(BaseModel):
    session_id: str
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=2000)


def build_app(stt_url: str, tts_url: str, key: str, secret: bytes = DEV_SECRET,
              extra_origins: tuple[str, ...] = (), llm_kind: str = "stub") -> FastAPI:
    def voice_factory(sid: str) -> GnaniVoice:
        return GnaniVoice(SttSession(stt_url, stt_headers(key, session_id=sid)),
                          lambda: GnaniTTS(key, voice=settings.gnani_voice, url=tts_url))

    # Stub LLM = fixed judgments (S4 plumbing). `--llm groq` wires the real S5 adapter so the
    # owner can run the S5 GATE (a real interview whose event log can be exported). The Groq key
    # is read from the environment via settings and never printed.
    groq_client: httpx.AsyncClient | None = None
    if llm_kind == "groq":
        if not settings.groq_api_key:
            sys.exit("GROQ_API_KEY is not set (needed for --llm groq)")
        groq_client = httpx.AsyncClient()
        llm = GroqTurnJudge(settings.groq_api_key, client=groq_client,
                            model=settings.groq_model, fallback_model=settings.groq_fallback_model,
                            url=settings.groq_url)
    else:
        llm = StubLlm()

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if groq_client is not None:   # own and close the HTTP client we opened
                await groq_client.aclose()

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[*WEB_ORIGINS, *extra_origins], allow_methods=["GET", "POST"], allow_headers=["*"])
    app.include_router(router)
    backend = MemoryBackend(DEV_CONFIG)
    app.state.gateway = GatewayDeps(backend=backend, voice_factory=voice_factory, llm=llm,
                                    secret=secret, owner="dev-s4")

    feedback: dict[str, dict] = {}                   # session_id -> {rating, comment}; in memory, DEV ONLY (personal data: never logged)

    def completed(sid: str) -> bool:
        return any(e.get("type") == "SESSION_COMPLETED" for e in backend.events.get(sid, []))

    @app.post("/dev/feedback")
    async def post_feedback(body: FeedbackIn) -> dict:
        try:
            sid = str(uuid.UUID(body.session_id))
        except ValueError:
            raise HTTPException(422, "bad session id") from None
        if not completed(sid):                       # only someone who actually finished the interview can rate it
            raise HTTPException(409, "interview not completed")
        if sid in feedback:
            raise HTTPException(409, "feedback already submitted")
        feedback[sid] = {"rating": body.rating, "comment": body.comment}
        return {"ok": True}

    @app.get("/dev/feedback")
    async def get_feedback() -> dict:
        # DEV ONLY export for the owner; the comments are the candidate's own words.
        return {"feedback": [{"session_id": sid, **f} for sid, f in feedback.items()]}

    @app.get("/dev/sessions")
    async def sessions() -> dict:
        # DEV ONLY: every session held in memory, oldest first, so the owner needn't dig out an id.
        return {"sessions": [{"session_id": sid, "events": len(evs), "last_type": evs[-1]["type"] if evs else None}
                             for sid, evs in backend.events.items()]}

    @app.get("/dev/events/{session_id}")
    async def events(session_id: str) -> dict:
        # DEV ONLY: the in-memory event log for one session (GATE S5 export). Contains transcript text.
        return {"session_id": session_id, "events": backend.events.get(session_id, [])}

    @app.get("/dev/ticket")
    async def ticket(session_id: str | None = None) -> dict:
        try:                                         # a client may reconnect to its own session; anything else is new
            sid = str(uuid.UUID(session_id)) if session_id else str(uuid.uuid4())
        except ValueError:
            sid = str(uuid.uuid4())
        if completed(sid):                           # a finished interview cannot be re-entered or resumed
            raise HTTPException(403, "interview already completed")
        return {"session_id": sid, "ticket": mint_token(secret, sid, ttl_s=settings.ws_token_ttl_s)}

    return app


@contextlib.asynccontextmanager
async def _fake_urls() -> AsyncIterator[tuple[str, str, str]]:
    from tests import fake_gnani
    async with fake_gnani.start() as server:
        base = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        yield base + "/stt/v3/stream", base + "/api/v1/tts", "fake"


async def _serve(app: FastAPI, port: int) -> None:
    await uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")).serve()


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", choices=["fake", "gnani"], default="fake")
    ap.add_argument("--llm", choices=["stub", "groq"], default="stub", help="stub judgments, or the real S5 Groq adapter")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--web-origin", action="append", default=[], help="extra allowed page origin, e.g. http://localhost:3100")
    args = ap.parse_args()
    if args.provider == "gnani":
        key = os.environ.get("GNANI_API_KEY") or sys.exit("GNANI_API_KEY is not set")
        await _serve(build_app(settings.gnani_stt_url, settings.gnani_tts_url, key,
                               extra_origins=tuple(args.web_origin), llm_kind=args.llm), args.port)
    else:
        async with _fake_urls() as (stt, tts, key):
            await _serve(build_app(stt, tts, key, extra_origins=tuple(args.web_origin), llm_kind=args.llm), args.port)
    return 0


if __name__ == "__main__":
    import asyncio
    sys.exit(asyncio.run(main()))
