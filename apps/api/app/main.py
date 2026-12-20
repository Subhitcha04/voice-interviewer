"""FastAPI app: product API + voice gateway + (optionally) the evaluation worker, one image, three roles.

    uvicorn app.main:app --host 0.0.0.0 --port 8000        APP_ROLE=all (default): API + gateway + in-process worker
    APP_ROLE=web    API + gateway only          python -m app.worker    worker only (scale separately)

Required for a working interview: DATABASE_URL, GNANI_API_KEY, GROQ_API_KEY, SESSION_TOKEN_SECRET (>=16 chars),
RECRUITER_TOKEN, and GEMINI_API_KEY or GROQ_API_KEY for evaluation. GET /readyz says which one is missing.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

import asyncpg
import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.db.migrate import apply_schema
from app.engine.ports import InterviewConfig
from app.gateway.adapters import GnaniVoice
from app.gateway.backends import PgBackend
from app.gateway.deps import GatewayDeps
from app.gateway.ws import router as gateway_router
from app.llm.eval_factory import build_evaluator
from app.llm.groq_turn import GroqTurnJudge
from app.observability import loop_lag_monitor
from app.product import api as product_api
from app.product.completion import on_session_completed
from app.product.config_builder import snapshot_to_config
from app.voice.gnani import GnaniTTS, stt_headers
from app.voice.stt_session import SttSession
from app.worker import run_worker

log = logging.getLogger("app")


def _secret() -> bytes:
    return settings.session_token_secret.encode()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # Pool size 10 per pod; put PgBouncer in front before running many pods (docs/SCALING.md).
    pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=10)
    app.state.pool = pool
    if settings.auto_migrate:
        async with pool.acquire() as conn:
            await apply_schema(conn)
    http = httpx.AsyncClient()
    app.state.http = http
    app.state.gnani_key_configured = bool(settings.gnani_api_key)
    secret = _secret()
    secret_ok = len(secret) >= 16
    if not secret_ok:
        log.error("SESSION_TOKEN_SECRET is missing or shorter than 16 characters: share links, tickets and the gateway are OFF")
    app.state.product = product_api.ProductDeps(
        pool=pool, secret=secret if secret_ok else b"\0" * 16, recruiter_token=settings.recruiter_token if secret_ok else "",
        web_url=settings.public_web_url, groq_key=settings.groq_api_key, groq_url=settings.groq_url,
        groq_model=settings.groq_model, http=http, trust_proxy=settings.trust_proxy,
        limiter=product_api.RateLimiter(scale=settings.rate_limit_scale))

    async def load_config(sid: str) -> InterviewConfig:
        snap = await pool.fetchval("SELECT config_snapshot FROM sessions WHERE id = $1::uuid", sid)
        return snapshot_to_config(json.loads(snap) if isinstance(snap, str) else snap)

    if secret_ok and settings.gnani_api_key and settings.groq_api_key:
        def voice_factory(sid: str) -> GnaniVoice:
            return GnaniVoice(SttSession(settings.gnani_stt_url, stt_headers(settings.gnani_api_key, session_id=sid)),
                              lambda: GnaniTTS(settings.gnani_api_key, voice=settings.gnani_voice, url=settings.gnani_tts_url))
        llm = GroqTurnJudge(settings.groq_api_key, client=http, model=settings.groq_model,
                            fallback_model=settings.groq_fallback_model, url=settings.groq_url)
        app.state.gateway = GatewayDeps(
            backend=PgBackend(pool, load_config), voice_factory=voice_factory, llm=llm, secret=secret,
            owner=settings.instance_id, lease_ttl_s=settings.lease_ttl_s, lease_renew_s=settings.lease_renew_s,
            on_completed=lambda sid: on_session_completed(pool, sid))
    else:
        log.error("voice gateway is OFF: need SESSION_TOKEN_SECRET (>=16), GNANI_API_KEY and GROQ_API_KEY")

    bg: list[asyncio.Task] = [asyncio.create_task(loop_lag_monitor(), name="loop-lag")]
    stop = asyncio.Event()
    if settings.app_role == "all":
        evaluator = await build_evaluator(settings, http, gemini_model_explicit="GEMINI_MODEL" in os.environ)
        if evaluator is None:
            log.error("no GEMINI_API_KEY or GROQ_API_KEY: evaluations will queue but not run")
        bg.append(asyncio.create_task(run_worker(pool, evaluator, stop, worker_id=settings.instance_id, poll_s=settings.worker_poll_s),
                                      name="eval-worker"))
    try:
        yield
    finally:
        stop.set()
        for t in bg:
            t.cancel()
        await asyncio.gather(*bg, return_exceptions=True)
        await http.aclose()
        await pool.close()


app = FastAPI(title="Voice Interviewer API", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
                   allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type", "X-Resume-Token"])
product_api.install_error_handlers(app)
app.include_router(gateway_router)
app.include_router(product_api.router)
app.include_router(product_api.ops)
