"""HTTP API: recruiter (Bearer token) and candidate (share link + resume token) endpoints.

Auth model, said plainly:
  * Recruiter: one shared secret (RECRUITER_TOKEN) as `Authorization: Bearer`. That is enough for ONE hiring team and is
    deliberately minimal (the brief says keep the recruiter side small). It is not per-user: no individual audit trail, no
    revocation short of rotating the token. Per-user login (OIDC) replaces `require_recruiter` without touching the routes.
  * Candidate: the share link only lets someone START (name + email + explicit consent). Everything after that needs the
    resume token returned at start (256 random bits, only its hash is stored), sent as `X-Resume-Token`.
"""
from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import asyncpg
import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field, ValidationError

from app.observability import METRICS
from app.product import review, service
from app.product.config_builder import (Competency, InterviewDef, plan_preview, slugify)
from app.product.draft import draft_competencies
from app.product.service import ProductError


class RateLimiter:
    """Sliding window, in memory, per process. Good against a careless script, not a distributed attacker: put a real limiter
    (ingress / WAF) in front for that. Documented in docs/OPERATIONS.md."""

    def __init__(self, now=time.monotonic, scale: float = 1.0) -> None:
        self._now, self._hits, self._scale = now, defaultdict(deque), scale   # scale>1 loosens every limit (load tests only)

    def check(self, key: str, limit: int, window_s: float) -> None:
        q, t = self._hits[key], self._now()
        while q and q[0] <= t - window_s:
            q.popleft()
        if len(q) >= limit * self._scale:
            raise ProductError(429, "rate_limited", "Too many attempts. Please wait a few minutes and try again.")
        q.append(t)
        if len(self._hits) > 20000:                                 # bound memory: drop idle keys
            for k in [k for k, v in self._hits.items() if not v]:
                del self._hits[k]


@dataclass
class ProductDeps:
    pool: asyncpg.Pool
    secret: bytes                       # HMAC secret for share links, tickets and ip hashes
    recruiter_token: str
    web_url: str
    ticket_ttl_s: float = 30.0
    groq_key: str = ""
    groq_url: str = ""
    groq_model: str = ""
    http: httpx.AsyncClient | None = None
    trust_proxy: bool = False
    limiter: RateLimiter = field(default_factory=RateLimiter)   # main.py replaces it using RATE_LIMIT_SCALE
    _org: UUID | None = None

    async def org(self) -> UUID:
        if self._org is None:
            self._org = await service.ensure_org(self.pool)
        return self._org


router = APIRouter(prefix="/api")


def deps_of(request: Request) -> ProductDeps:
    d = getattr(request.app.state, "product", None)
    if d is None:
        raise ProductError(503, "unavailable", "The product API is not configured on this instance.")
    return d


def client_ip(request: Request, d: ProductDeps) -> str:
    if d.trust_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    return request.client.host if request.client else "unknown"


async def require_recruiter(request: Request, authorization: str = Header(default="")) -> ProductDeps:
    d = deps_of(request)
    if not d.recruiter_token:
        raise ProductError(503, "recruiter_disabled", "RECRUITER_TOKEN is not set on the server.")
    supplied = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    if not hmac.compare_digest(supplied.encode(), d.recruiter_token.encode()):
        d.limiter.check(f"badtoken:{client_ip(request, d)}", 20, 300)       # slow down guessing
        raise ProductError(401, "unauthorized", "Invalid recruiter token.")
    return d


def _uuid(s: str) -> UUID:
    try:
        return UUID(s)
    except ValueError:
        raise ProductError(404, "not_found") from None


def install_error_handlers(app) -> None:
    @app.exception_handler(ProductError)
    async def _pe(_r: Request, e: ProductError):
        return JSONResponse({"error": e.code, "message": e.message}, status_code=e.status)

    @app.exception_handler(ValidationError)
    async def _ve(_r: Request, e: ValidationError):            # recruiter-supplied InterviewDef failed validation
        msgs = [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg'].removeprefix('Value error, ')}" for err in e.errors()[:5]]
        return JSONResponse({"error": "invalid", "message": "; ".join(msgs)}, status_code=422)


# ----------------------------------------------------------------------------------------------- recruiter
class CriterionIn(BaseModel):
    label: str = Field(min_length=2, max_length=80)
    weight: float = Field(default=1.0, gt=0, le=100)


class DraftIn(BaseModel):
    title: str = Field(min_length=2, max_length=80)
    jd: str = Field(default="", max_length=8000)
    duration_min: int = Field(default=25, ge=10, le=60)
    criteria: list[CriterionIn] = Field(min_length=2, max_length=6)


@router.get("/me")
async def me(_d: ProductDeps = Depends(require_recruiter)) -> dict:
    return {"ok": True}


@router.post("/interviews/draft")
async def draft(body: DraftIn, d: ProductDeps = Depends(require_recruiter)) -> dict:
    d.limiter.check("draft", 60, 3600)
    labels = [c.label.strip() for c in body.criteria]
    if len({slugify(x) for x in labels}) != len(labels):
        raise ProductError(422, "duplicate_criteria", "Two criteria are the same. Merge or rename them.")
    comps, source = await draft_competencies(title=body.title, jd=body.jd, criteria=labels, api_key=d.groq_key, client=d.http or httpx.AsyncClient(),
                                             url=d.groq_url, model=d.groq_model)
    for c, crit in zip(comps, body.criteria):
        c.weight = crit.weight
    idef = InterviewDef(title=body.title, jd=body.jd, duration_min=body.duration_min, competencies=comps)
    return {"source": source, "definition": idef.model_dump(), "plan": plan_preview(idef)}


@router.post("/interviews/preview")
async def preview(idef: InterviewDef, _d: ProductDeps = Depends(require_recruiter)) -> dict:
    return {"definition": idef.model_dump(), "plan": plan_preview(idef)}


@router.post("/interviews")
async def publish(idef: InterviewDef, d: ProductDeps = Depends(require_recruiter)) -> dict:
    out = await service.create_interview(d.pool, await d.org(), idef)
    out["share_url"] = f"{d.web_url.rstrip('/')}/i/{service.make_share_token(d.secret, UUID(out['id']))}"
    return out


@router.get("/interviews")
async def list_interviews(d: ProductDeps = Depends(require_recruiter)) -> dict:
    return {"interviews": await service.list_interviews(d.pool, await d.org())}


@router.get("/interviews/{iid}")
async def interview(iid: str, d: ProductDeps = Depends(require_recruiter)) -> dict:
    cid = _uuid(iid)
    out = await service.interview_detail(d.pool, await d.org(), cid)
    out["share_url"] = f"{d.web_url.rstrip('/')}/i/{service.make_share_token(d.secret, cid)}"
    return out


class AcceptingIn(BaseModel):
    accepting: bool


@router.post("/interviews/{iid}/accepting")
async def accepting(iid: str, body: AcceptingIn, d: ProductDeps = Depends(require_recruiter)) -> dict:
    await service.set_accepting(d.pool, await d.org(), _uuid(iid), body.accepting)
    return {"accepting": body.accepting}


@router.get("/sessions/{sid}/review")
async def session_review(sid: str, d: ProductDeps = Depends(require_recruiter)) -> dict:
    return await review.build_review(d.pool, await d.org(), _uuid(sid))


class DecisionIn(BaseModel):
    decision: str
    note: str = Field(default="", max_length=2000)


@router.post("/sessions/{sid}/decision")
async def decision(sid: str, body: DecisionIn, d: ProductDeps = Depends(require_recruiter)) -> dict:
    return await service.record_decision(d.pool, await d.org(), _uuid(sid), body.decision, body.note)


@router.post("/sessions/{sid}/allow-retry")
async def allow_retry(sid: str, d: ProductDeps = Depends(require_recruiter)) -> dict:
    await service.allow_retry(d.pool, await d.org(), _uuid(sid))
    return {"ok": True}


@router.post("/sessions/{sid}/reevaluate")
async def reevaluate(sid: str, d: ProductDeps = Depends(require_recruiter)) -> dict:
    from app.product.completion import requeue_dead
    if not await requeue_dead(d.pool, await d.org(), _uuid(sid)):
        raise ProductError(409, "not_retryable", "Only an evaluation that failed can be retried.")
    return {"ok": True}


@router.get("/metrics/quality")
async def quality(days: int = 7, d: ProductDeps = Depends(require_recruiter)) -> dict:
    return await review.quality_overview(d.pool, await d.org(), days)


# ----------------------------------------------------------------------------------------------- candidate
class StartIn(BaseModel):
    name: str = Field(max_length=100)
    email: str = Field(max_length=254)
    consent: bool
    disclosure_version: str = Field(max_length=40)


def _config_id(d: ProductDeps, token: str) -> UUID:
    cid = service.parse_share_token(d.secret, token)
    if cid is None:
        raise ProductError(404, "not_found", "This interview link is not valid.")
    return cid


@router.get("/join/{token}")
async def join_info(token: str, request: Request) -> dict:
    d = deps_of(request)
    d.limiter.check(f"join-info:{client_ip(request, d)}", 120, 300)
    return await service.join_info(d.pool, _config_id(d, token))


@router.post("/join/{token}/start")
async def join_start(token: str, body: StartIn, request: Request) -> dict:
    d = deps_of(request)
    ip = client_ip(request, d)
    d.limiter.check(f"start:{ip}", 12, 600)
    return await service.start_session(d.pool, d.secret, _config_id(d, token), name=body.name, email=body.email,
                                       consent=body.consent, disclosure_version=body.disclosure_version, ip=ip,
                                       user_agent=request.headers.get("user-agent", ""))


@router.post("/sessions/{sid}/ticket")
async def ticket(sid: str, request: Request, x_resume_token: str = Header(default="")) -> dict:
    d = deps_of(request)
    d.limiter.check(f"ticket:{sid}", 60, 60)
    return await service.issue_ticket(d.pool, d.secret, _uuid(sid), x_resume_token, d.ticket_ttl_s)


class FeedbackIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=2000)


@router.post("/sessions/{sid}/feedback")
async def feedback(sid: str, body: FeedbackIn, request: Request, x_resume_token: str = Header(default="")) -> dict:
    d = deps_of(request)
    d.limiter.check(f"fb:{sid}", 10, 600)
    await service.submit_feedback(d.pool, _uuid(sid), x_resume_token, body.rating, body.comment.strip())
    return {"ok": True}


# ----------------------------------------------------------------------------------------------- ops
ops = APIRouter()


@ops.get("/healthz")
async def healthz(request: Request) -> dict:
    """Liveness + DB. Cheap; safe for a load balancer."""
    pool = getattr(request.app.state, "pool", None)
    ok = False
    if pool is not None:
        async with pool.acquire() as c:
            ok = await c.fetchval("SELECT 1") == 1
    return {"status": "ok" if ok else "degraded", "db": ok}


@ops.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    """Readiness: can this pod run an interview? (DB, gateway wired, provider key present)."""
    st = request.app.state
    checks = {"db": getattr(st, "pool", None) is not None, "gateway": getattr(st, "gateway", None) is not None,
              "recruiter_token": bool(getattr(getattr(st, "product", None), "recruiter_token", "")),
              "gnani_key": bool(getattr(st, "gnani_key_configured", False))}
    if checks["db"]:
        try:
            async with st.pool.acquire() as c:
                checks["db"] = await c.fetchval("SELECT 1") == 1
        except Exception:  # noqa: BLE001
            checks["db"] = False
    ok = checks["db"] and checks["gateway"] and checks["gnani_key"]
    return JSONResponse({"ready": ok, "checks": checks}, status_code=200 if ok else 503)


@ops.get("/metrics")
async def metrics(request: Request, authorization: str = Header(default="")) -> PlainTextResponse:
    d = deps_of(request)
    supplied = authorization[7:] if authorization.lower().startswith("bearer ") else ""
    if not d.recruiter_token or not hmac.compare_digest(supplied.encode(), d.recruiter_token.encode()):
        raise ProductError(401, "unauthorized")
    return PlainTextResponse(METRICS.render(), media_type="text/plain; version=0.0.4")
