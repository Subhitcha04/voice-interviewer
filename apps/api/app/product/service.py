"""Product data access: interviews, join/consent/session creation, tickets, review, decision, feedback.

Everything here takes an asyncpg pool and plain values, returns plain dicts, and raises `ProductError(status, code)` for
anything the API should turn into an HTTP error. No FastAPI imports: this layer is tested directly against Postgres.

Secrets: the share link is an HMAC of the interview id (recoverable, revocable with `accepting=false`, unguessable);
the resume token is 256 random bits whose SHA-256 is all we store.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import asyncpg

from app.gateway.protocol import mint_token
from app.product.config_builder import (DISCLOSURE_TEXT, DISCLOSURE_VERSION, InterviewDef, build_snapshot,
                                        plan_preview, rubric_version)

DECISIONS = ("advance", "reject", "hold")
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
ACTIVE_BLOCK = ("COMPLETED", "ABANDONED", "CONSENT_DECLINED")
SESSION_TTL = timedelta(days=7)


class ProductError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message or code


def _j(v: Any) -> Any:
    return json.loads(v) if isinstance(v, (str, bytes)) else v


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# ------------------------------------------------------------------------------------------- share links
def make_share_token(secret: bytes, config_id: UUID) -> str:
    raw = config_id.bytes
    mac = hmac.new(secret, b"share:" + raw, hashlib.sha256).digest()[:16]
    return base64.urlsafe_b64encode(raw + mac).rstrip(b"=").decode()


def parse_share_token(secret: bytes, token: str) -> UUID | None:
    try:
        blob = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
        raw, mac = blob[:16], blob[16:]
        good = hmac.new(secret, b"share:" + raw, hashlib.sha256).digest()[:16]
        if len(blob) != 32 or not hmac.compare_digest(mac, good):
            return None
        return UUID(bytes=raw)
    except Exception:  # noqa: BLE001 - any malformed token is simply "not a link"
        return None


# ------------------------------------------------------------------------------------------- org
async def ensure_org(pool: asyncpg.Pool) -> UUID:
    row = await pool.fetchval("SELECT id FROM organizations ORDER BY created_at LIMIT 1")
    if row:
        return row
    return await pool.fetchval("INSERT INTO organizations (name) VALUES ('Default') RETURNING id")


# ------------------------------------------------------------------------------------------- interviews
async def create_interview(pool: asyncpg.Pool, org: UUID, d: InterviewDef) -> dict[str, Any]:
    rv = rubric_version(d)
    async with pool.acquire() as c, c.transaction():
        role = await c.fetchval("INSERT INTO roles (org_id, title) VALUES ($1, $2) RETURNING id", org, d.title)
        await c.execute("INSERT INTO job_descriptions (org_id, role_id, version, text) VALUES ($1, $2, 1, $3)", org, role, d.jd)
        cid = await c.fetchval(
            """INSERT INTO interview_configs (org_id, role_id, version, config, rubric_version, status)
               VALUES ($1, $2, 1, $3::jsonb, $4, 'published') RETURNING id""",
            org, role, d.model_dump_json(), rv)
        await c.execute("INSERT INTO audit_logs (org_id, actor, action, target) VALUES ($1, 'recruiter', 'interview.publish', $2)",
                        org, str(cid))
    return {"id": str(cid), "rubric_version": rv, "plan": plan_preview(d)}


async def list_interviews(pool: asyncpg.Pool, org: UUID) -> list[dict[str, Any]]:
    rows = await pool.fetch(
        """SELECT ic.id, r.title, ic.created_at, ic.accepting, ic.config,
                  count(s.id) FILTER (WHERE s.state <> 'CONSENT_DECLINED') AS started,
                  count(s.id) FILTER (WHERE s.state = 'COMPLETED') AS completed,
                  count(er.id) AS reports,
                  count(er.id) FILTER (WHERE er.human_decision IS NULL) AS undecided
             FROM interview_configs ic JOIN roles r ON r.id = ic.role_id
             LEFT JOIN sessions s ON s.config_id = ic.id
             LEFT JOIN evaluation_reports er ON er.session_id = s.id
            WHERE ic.org_id = $1 GROUP BY ic.id, r.title ORDER BY ic.created_at DESC LIMIT 200""", org)
    return [{"id": str(r["id"]), "title": r["title"], "created_at": r["created_at"].isoformat(), "accepting": r["accepting"],
             "duration_min": (_j(r["config"]) or {}).get("duration_min"), "started": r["started"], "completed": r["completed"],
             "reports": r["reports"], "undecided": r["undecided"]} for r in rows]


async def interview_detail(pool: asyncpg.Pool, org: UUID, config_id: UUID) -> dict[str, Any]:
    ic = await pool.fetchrow("SELECT ic.*, r.title FROM interview_configs ic JOIN roles r ON r.id = ic.role_id "
                             "WHERE ic.id = $1 AND ic.org_id = $2", config_id, org)
    if ic is None:
        raise ProductError(404, "not_found")
    cfg = _j(ic["config"])
    rows = await pool.fetch(
        """SELECT s.id, s.state, s.created_at, s.completed_at, s.time_used_ms, ca.name, ca.email,
                  er.id IS NOT NULL AS has_report, er.human_decision, er.report -> 'overall' AS overall,
                  (SELECT status FROM jobs j WHERE j.idempotency_key = 'evaluate_session:' || s.id::text || ':' || ic.rubric_version) AS job_status
             FROM sessions s JOIN candidates ca ON ca.id = s.candidate_id
             JOIN interview_configs ic ON ic.id = s.config_id
             LEFT JOIN evaluation_reports er ON er.session_id = s.id
            WHERE s.config_id = $1 AND s.state <> 'CONSENT_DECLINED' ORDER BY s.created_at DESC LIMIT 500""", config_id)
    out = []
    for r in rows:
        ov = _j(r["overall"]) if r["overall"] is not None else None
        if r["state"] != "COMPLETED":
            status = "in_progress" if r["state"] not in ("ABANDONED",) else "abandoned"
        elif r["has_report"]:
            status = "decided" if r["human_decision"] else "ready"
        else:
            status = "evaluation_failed" if r["job_status"] == "dead" else "evaluating"
        out.append({"session_id": str(r["id"]), "name": r["name"], "email": r["email"], "state": r["state"], "status": status,
                    "started_at": r["created_at"].isoformat(), "minutes": round((r["time_used_ms"] or 0) / 60000, 1),
                    "recommendation": ov and ov.get("recommendation"), "weighted_score": ov and ov.get("weighted_score"),
                    "confidence": ov and ov.get("confidence"), "decision": r["human_decision"]})
    return {"id": str(config_id), "title": ic["title"], "accepting": ic["accepting"], "duration_min": cfg["duration_min"],
            "rubric_version": ic["rubric_version"], "plan": plan_preview(InterviewDef.model_validate(cfg)),
            "competencies": [{"key": c["key"], "label": c["label"], "weight": c["weight"]} for c in cfg["competencies"]],
            "candidates": out}


async def set_accepting(pool: asyncpg.Pool, org: UUID, config_id: UUID, accepting: bool) -> None:
    n = await pool.fetchval("UPDATE interview_configs SET accepting = $3 WHERE id = $1 AND org_id = $2 RETURNING 1",
                            config_id, org, accepting)
    if n is None:
        raise ProductError(404, "not_found")


# ------------------------------------------------------------------------------------------- join / consent
async def join_info(pool: asyncpg.Pool, config_id: UUID) -> dict[str, Any]:
    ic = await pool.fetchrow("SELECT ic.config, ic.accepting, r.title FROM interview_configs ic JOIN roles r ON r.id = ic.role_id "
                             "WHERE ic.id = $1", config_id)
    if ic is None:
        raise ProductError(404, "not_found", "This interview link is not valid.")
    cfg = _j(ic["config"])
    return {"title": ic["title"], "duration_min": cfg["duration_min"], "accepting": ic["accepting"],
            "disclosure": {"version": DISCLOSURE_VERSION, "text": DISCLOSURE_TEXT}}


def _ip_hash(secret: bytes, ip: str) -> str:
    return hmac.new(secret, b"ip:" + ip.encode(), hashlib.sha256).hexdigest()[:32]


async def start_session(pool: asyncpg.Pool, secret: bytes, config_id: UUID, *, name: str, email: str, consent: bool,
                        disclosure_version: str, ip: str, user_agent: str) -> dict[str, Any]:
    name, email = re.sub(r"\s+", " ", name or "").strip(), (email or "").strip().lower()
    if not (1 <= len(name) <= 100):
        raise ProductError(422, "bad_name", "Please enter your name.")
    if len(email) > 254 or not _EMAIL.match(email):
        raise ProductError(422, "bad_email", "Please enter a valid email address.")
    if disclosure_version != DISCLOSURE_VERSION:
        raise ProductError(409, "disclosure_changed", "The notice changed. Please reload the page and read it again.")
    resume = secrets.token_urlsafe(32)
    async with pool.acquire() as c, c.transaction():
        ic = await c.fetchrow("SELECT ic.org_id, ic.config, ic.rubric_version, ic.accepting, r.title FROM interview_configs ic "
                              "JOIN roles r ON r.id = ic.role_id WHERE ic.id = $1", config_id)
        if ic is None:
            raise ProductError(404, "not_found", "This interview link is not valid.")
        if not ic["accepting"]:
            raise ProductError(410, "closed", "This interview is no longer accepting candidates.")
        org = ic["org_id"]
        await c.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"join:{config_id}:{email}")   # one start per (interview, email) at a time
        cand = await c.fetchval(
            """INSERT INTO candidates (org_id, name, email) VALUES ($1, $2, $3)
               ON CONFLICT (org_id, email) DO UPDATE SET name = EXCLUDED.name RETURNING id""", org, name, email)
        prior = await c.fetchrow(
            """SELECT s.id, s.state FROM sessions s JOIN invitations i ON i.id = s.invitation_id
                WHERE s.candidate_id = $1 AND s.config_id = $2 AND s.state <> 'CONSENT_DECLINED' AND i.revoked_at IS NULL
                ORDER BY s.created_at DESC LIMIT 1""", cand, config_id)
        if consent and prior is not None:
            if prior["state"] == "COMPLETED":
                raise ProductError(409, "already_completed", "You have already completed this interview.")
            raise ProductError(409, "already_started", "You already started this interview. Reopen the link in the browser you used "
                                                      "before, or ask the hiring team to let you start again.")
        inv = await c.fetchval(
            """INSERT INTO invitations (org_id, candidate_id, config_id, token_hash, expires_at)
               VALUES ($1, $2, $3, $4, $5) RETURNING id""", org, cand, config_id, sha256(resume),
            datetime.now(timezone.utc) + SESSION_TTL)
        sid = await c.fetchval("SELECT gen_random_uuid()")
        d = InterviewDef.model_validate(_j(ic["config"]))
        snap = build_snapshot(d, session_id=str(sid), candidate_name=name, rubric=ic["rubric_version"])
        state = "CREATED" if consent else "CONSENT_DECLINED"
        await c.execute(
            """INSERT INTO sessions (id, org_id, invitation_id, state, config_snapshot, resume_token_hash, candidate_id, config_id)
               VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8)""",
            sid, org, inv, state, json.dumps(snap), sha256(resume), cand, config_id)
        await c.execute(
            """INSERT INTO consents (session_id, org_id, disclosure_version, disclosure_text_hash, granted, ip_hash, user_agent)
               VALUES ($1, $2, $3, $4, $5, $6, $7)""",
            sid, org, DISCLOSURE_VERSION, sha256(DISCLOSURE_TEXT), consent, _ip_hash(secret, ip), (user_agent or "")[:300])
    if not consent:
        return {"declined": True}
    return {"session_id": str(sid), "resume_token": resume}


async def _session_for_token(pool: asyncpg.Pool, sid: UUID, resume_token: str) -> asyncpg.Record:
    r = await pool.fetchrow("SELECT id, state, resume_token_hash, org_id FROM sessions WHERE id = $1", sid)
    ok = r is not None and r["resume_token_hash"] is not None and hmac.compare_digest(r["resume_token_hash"], sha256(resume_token or ""))
    if not ok:                                              # same answer for "no such session" and "wrong token"
        raise ProductError(403, "forbidden")
    return r


async def issue_ticket(pool: asyncpg.Pool, secret: bytes, sid: UUID, resume_token: str, ttl_s: float) -> dict[str, Any]:
    r = await _session_for_token(pool, sid, resume_token)
    if r["state"] == "COMPLETED":
        raise ProductError(403, "completed", "This interview is already complete.")
    if r["state"] in ("ABANDONED", "CONSENT_DECLINED"):
        raise ProductError(403, "closed", "This interview is closed.")
    inv = await pool.fetchrow("SELECT i.expires_at, i.revoked_at FROM invitations i JOIN sessions s ON s.invitation_id = i.id WHERE s.id = $1", sid)
    if inv["revoked_at"] is not None or inv["expires_at"] < datetime.now(timezone.utc):
        raise ProductError(403, "closed", "This interview link has expired.")
    return {"session_id": str(sid), "ticket": mint_token(secret, str(sid), ttl_s=ttl_s)}


async def submit_feedback(pool: asyncpg.Pool, sid: UUID, resume_token: str, rating: int, comment: str) -> None:
    r = await _session_for_token(pool, sid, resume_token)
    if r["state"] != "COMPLETED":
        raise ProductError(409, "not_completed", "Feedback opens after the interview.")
    if not 1 <= rating <= 5 or len(comment) > 2000:
        raise ProductError(422, "bad_feedback")
    done = await pool.fetchval("INSERT INTO session_feedback (session_id, org_id, rating, comment) VALUES ($1, $2, $3, $4) "
                               "ON CONFLICT DO NOTHING RETURNING 1", sid, r["org_id"], rating, comment)
    if done is None:
        raise ProductError(409, "duplicate")


# ------------------------------------------------------------------------------------------- recruiter: review
async def allow_retry(pool: asyncpg.Pool, org: UUID, sid: UUID) -> None:
    """Hand a candidate a fresh start (browser died, wrong device). Only for an interview that never completed."""
    async with pool.acquire() as c, c.transaction():
        r = await c.fetchrow("SELECT state, invitation_id FROM sessions WHERE id = $1 AND org_id = $2 FOR UPDATE", sid, org)
        if r is None:
            raise ProductError(404, "not_found")
        if r["state"] == "COMPLETED":
            raise ProductError(409, "completed", "A completed interview cannot be reset.")
        await c.execute("UPDATE invitations SET revoked_at = now() WHERE id = $1", r["invitation_id"])
        await c.execute("UPDATE sessions SET state = 'ABANDONED', lease_expires_at = NULL, lease_owner = NULL WHERE id = $1", sid)
        await c.execute("INSERT INTO audit_logs (org_id, actor, action, target) VALUES ($1, 'recruiter', 'session.allow_retry', $2)", org, str(sid))


async def record_decision(pool: asyncpg.Pool, org: UUID, sid: UUID, decision: str, note: str) -> dict[str, Any]:
    if decision not in DECISIONS:
        raise ProductError(422, "bad_decision")
    note = (note or "").strip()[:2000]
    async with pool.acquire() as c, c.transaction():
        r = await c.fetchrow("SELECT id, human_decision, decision_note FROM evaluation_reports WHERE session_id = $1 AND org_id = $2 "
                             "ORDER BY created_at DESC LIMIT 1 FOR UPDATE", sid, org)
        if r is None:
            raise ProductError(409, "no_report", "There is no evaluation to decide on yet.")
        await c.execute("UPDATE evaluation_reports SET human_decision = $2, decision_note = $3, decided_at = now() WHERE id = $1",
                        r["id"], decision, note)
        await c.execute("INSERT INTO audit_logs (org_id, actor, action, target, diff) VALUES ($1, 'recruiter', 'report.decision', $2, $3::jsonb)",
                        org, str(sid), json.dumps({"from": r["human_decision"], "to": decision}))
    return {"decision": decision, "note": note}
