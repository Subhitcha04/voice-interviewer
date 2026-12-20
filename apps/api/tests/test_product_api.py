"""S7 product flow against real Postgres: recruiter publishes -> candidate consents + gets a ticket -> (interview happens) ->
evaluation job -> recruiter reviews and decides. The interview itself is replaced by a seeded event log (the voice path is
covered by the gateway tests); everything else is the real API, service layer, queue and evaluation pipeline."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.gateway.protocol import verify_token
from app.jobs.eval_worker import PgEvalStore, run_once
from app.product import api as papi
from app.product.completion import on_session_completed, requeue_dead, sweep
from app.product.service import make_share_token, parse_share_token
from tests.eval_fakes import events as sample_events, good_evaluator

pytestmark = pytest.mark.db
TOKEN = "recruiter-secret-token-for-tests"
SECRET = b"unit-test-secret-0123456789abcdef"
DEF = {"title": "Backend Engineer", "jd": "Build payment APIs.", "duration_min": 20, "competencies": [
    {"label": "Api", "weight": 3, "questions": ["How would you design a payments endpoint that is safe to retry?",
                                                "Walk me through making a create-payment call idempotent."],
     "expected_points": ["idempotency", "transactions"]},
    {"label": "Obs", "weight": 1, "questions": ["How do you monitor a production service after a release?"],
     "expected_points": ["metrics", "alerting"]}]}


@pytest_asyncio.fixture
async def client(pool):
    app = FastAPI()
    papi.install_error_handlers(app)
    app.include_router(papi.router)
    app.include_router(papi.ops)
    app.state.pool = pool
    app.state.product = papi.ProductDeps(pool=pool, secret=SECRET, recruiter_token=TOKEN, web_url="https://hire.example")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


R = {"Authorization": f"Bearer {TOKEN}"}


async def publish(client) -> tuple[str, str]:
    r = await client.post("/api/interviews", json=DEF, headers=R)
    assert r.status_code == 200, r.text
    body = r.json()
    return body["id"], body["share_url"].rsplit("/", 1)[1]


async def test_recruiter_endpoints_need_the_token(client):
    assert (await client.get("/api/interviews")).status_code == 401
    assert (await client.get("/api/interviews", headers={"Authorization": "Bearer nope"})).status_code == 401
    assert (await client.get("/api/interviews", headers=R)).status_code == 200


async def test_draft_without_llm_key_returns_editable_template_questions(client):
    r = await client.post("/api/interviews/draft", headers=R, json={
        "title": "Data Analyst", "jd": "SQL and dashboards", "duration_min": 25,
        "criteria": [{"label": "SQL"}, {"label": "Communication", "weight": 2}]})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["source"] == "template" and len(b["definition"]["competencies"]) == 2
    assert abs(sum(c["weight"] for c in b["definition"]["competencies"]) - 1.0) < 1e-6
    assert b["plan"]["allocations"][0]["minutes"] > 0


async def test_discriminatory_question_is_rejected_at_publish(client):
    bad = json.loads(json.dumps(DEF))
    bad["competencies"][0]["questions"] = ["Are you planning to have children in the next few years?"]
    r = await client.post("/api/interviews", json=bad, headers=R)
    assert r.status_code == 422 and "protected" in r.text


async def test_share_token_roundtrip_and_tamper(client):
    from uuid import uuid4
    cid = uuid4()
    t = make_share_token(SECRET, cid)
    assert parse_share_token(SECRET, t) == cid
    assert parse_share_token(SECRET, t[:-2] + "AA") is None
    assert parse_share_token(b"another-secret-0123456789", t) is None
    assert parse_share_token(SECRET, "garbage") is None


async def test_candidate_flow_consent_ticket_and_one_attempt(client, pool):
    iid, token = await publish(client)
    info = (await client.get(f"/api/join/{token}")).json()
    assert info["title"] == "Backend Engineer" and "AI interviewer" in info["disclosure"]["text"]
    ver = info["disclosure"]["version"]

    # declining consent creates NO usable session and no ticket
    r = await client.post(f"/api/join/{token}/start", json={"name": "Asha K", "email": "asha@example.com", "consent": False,
                                                           "disclosure_version": ver})
    assert r.json() == {"declined": True}

    r = await client.post(f"/api/join/{token}/start", json={"name": "Asha K", "email": "Asha@Example.com", "consent": True,
                                                           "disclosure_version": ver})
    assert r.status_code == 200, r.text
    sid, resume = r.json()["session_id"], r.json()["resume_token"]

    consent = await pool.fetchrow("SELECT granted, disclosure_version FROM consents WHERE session_id = $1::uuid", sid)
    assert consent["granted"] is True and consent["disclosure_version"] == ver
    snap = json.loads(await pool.fetchval("SELECT config_snapshot FROM sessions WHERE id = $1::uuid", sid))
    assert "I'm an AI interviewer" in snap["intro_text"] and "Asha" in snap["intro_text"]
    assert [q["competency"] for q in snap["questions"]] == ["api", "obs"]

    t = await client.post(f"/api/sessions/{sid}/ticket", headers={"X-Resume-Token": resume})
    assert t.status_code == 200
    verify_token(SECRET, t.json()["ticket"], sid)                      # a real, session-bound gateway ticket
    assert (await client.post(f"/api/sessions/{sid}/ticket", headers={"X-Resume-Token": "wrong"})).status_code == 403
    assert (await client.post(f"/api/sessions/{sid}/ticket")).status_code == 403

    # the same email cannot open a second interview while one is in progress (case-insensitive)
    r2 = await client.post(f"/api/join/{token}/start", json={"name": "Asha", "email": "asha@example.com", "consent": True,
                                                            "disclosure_version": ver})
    assert r2.status_code == 409 and r2.json()["error"] == "already_started"
    # feedback is closed until the interview is complete
    fb = await client.post(f"/api/sessions/{sid}/feedback", json={"rating": 5}, headers={"X-Resume-Token": resume})
    assert fb.status_code == 409


async def test_stale_disclosure_version_and_closed_link(client):
    iid, token = await publish(client)
    r = await client.post(f"/api/join/{token}/start", json={"name": "A B", "email": "ab@example.com", "consent": True,
                                                           "disclosure_version": "old"})
    assert r.status_code == 409 and r.json()["error"] == "disclosure_changed"
    assert (await client.post(f"/api/interviews/{iid}/accepting", json={"accepting": False}, headers=R)).status_code == 200
    ver = (await client.get(f"/api/join/{token}")).json()["disclosure"]["version"]
    r = await client.post(f"/api/join/{token}/start", json={"name": "A B", "email": "ab@example.com", "consent": True, "disclosure_version": ver})
    assert r.status_code == 410
    assert (await client.get("/api/join/not-a-token")).status_code == 404


async def test_allow_retry_lets_a_stuck_candidate_start_again(client, pool):
    iid, token = await publish(client)
    ver = (await client.get(f"/api/join/{token}")).json()["disclosure"]["version"]
    body = {"name": "Dev P", "email": "dev@example.com", "consent": True, "disclosure_version": ver}
    sid = (await client.post(f"/api/join/{token}/start", json=body)).json()["session_id"]
    assert (await client.post(f"/api/join/{token}/start", json=body)).status_code == 409
    assert (await client.post(f"/api/sessions/{sid}/allow-retry", headers=R)).status_code == 200
    assert (await client.post(f"/api/join/{token}/start", json=body)).status_code == 200


async def finish_interview(pool, sid: str):
    """Seed the durable event log of a finished interview and mark the session COMPLETED (what the gateway would have written)."""
    ev = sample_events()
    async with pool.acquire() as c:
        for e in ev:
            await c.execute("INSERT INTO conversation_events (session_id, seq, type, payload, created_at) VALUES ($1::uuid,$2,$3,$4::jsonb,$5)",
                            sid, e["seq"], e["type"], json.dumps(e["payload"]),
                            datetime.now(timezone.utc) + timedelta(seconds=e["seq"]))
        await c.execute("UPDATE sessions SET state='COMPLETED', last_seq=$2, time_used_ms=600000 WHERE id=$1::uuid", sid, len(ev))


async def test_full_review_and_decision_flow(client, pool):
    iid, token = await publish(client)
    ver = (await client.get(f"/api/join/{token}")).json()["disclosure"]["version"]
    r = (await client.post(f"/api/join/{token}/start", json={"name": "Meera S", "email": "meera@example.com", "consent": True,
                                                            "disclosure_version": ver})).json()
    sid, resume = r["session_id"], r["resume_token"]
    await finish_interview(pool, sid)

    await on_session_completed(pool, sid)
    await on_session_completed(pool, sid)                                  # idempotent: still ONE job
    assert await pool.fetchval("SELECT count(*) FROM jobs WHERE payload->>'session_id' = $1", sid) == 1
    assert (await client.post(f"/api/sessions/{sid}/ticket", headers={"X-Resume-Token": resume})).status_code == 403   # completed: no re-entry

    d = (await client.get(f"/api/interviews/{iid}", headers=R)).json()
    assert d["candidates"][0]["status"] == "evaluating"
    assert (await client.post(f"/api/sessions/{sid}/decision", json={"decision": "advance"}, headers=R)).status_code == 409   # nothing to decide yet

    assert await run_once(pool, "w1", PgEvalStore(pool), good_evaluator()) == "done"

    rv = (await client.get(f"/api/sessions/{sid}/review", headers=R)).json()
    assert rv["evaluation"] == "ready" and rv["consent"]["granted"] is True
    assert rv["report"]["overall"]["note"].startswith("Suggestion for human review")
    cands = [l for l in rv["transcript"] if l["role"] == "candidate"]
    assert cands and all(l["segment_id"].startswith("seg_") for l in cands)
    cited = {e["segment_id"] for c in rv["report"]["competencies"] for e in c["evidence"]}
    assert cited and cited <= {l["segment_id"] for l in cands}             # every quote points at a real transcript line
    assert rv["quality"]["candidate_turns"] >= 0 and "response_latency_ms" in rv["quality"]

    ok = await client.post(f"/api/sessions/{sid}/decision", json={"decision": "advance", "note": "Strong on idempotency"}, headers=R)
    assert ok.status_code == 200
    assert (await client.post(f"/api/sessions/{sid}/decision", json={"decision": "maybe"}, headers=R)).status_code == 422
    d = (await client.get(f"/api/interviews/{iid}", headers=R)).json()
    assert d["candidates"][0]["status"] == "decided" and d["candidates"][0]["decision"] == "advance"
    assert await pool.fetchval("SELECT count(*) FROM audit_logs WHERE action = 'report.decision' AND target = $1", sid) == 1

    fb = await client.post(f"/api/sessions/{sid}/feedback", json={"rating": 4, "comment": "smooth"}, headers={"X-Resume-Token": resume})
    assert fb.status_code == 200
    assert (await client.post(f"/api/sessions/{sid}/feedback", json={"rating": 4}, headers={"X-Resume-Token": resume})).status_code == 409
    q = (await client.get("/api/metrics/quality", headers=R)).json()
    assert q["candidate_rating"]["n"] >= 1 and q["completion_rate"] is not None


async def test_sweeper_enqueues_a_missed_completion_and_dead_jobs_can_be_retried(client, pool):
    iid, token = await publish(client)
    ver = (await client.get(f"/api/join/{token}")).json()["disclosure"]["version"]
    sid = (await client.post(f"/api/join/{token}/start", json={"name": "Ravi T", "email": "ravi@example.com", "consent": True,
                                                              "disclosure_version": ver})).json()["session_id"]
    await finish_interview(pool, sid)                                      # the gateway "crashed" before calling the hook
    assert (await sweep(pool))["enqueued"] >= 1
    assert await pool.fetchval("SELECT count(*) FROM jobs WHERE payload->>'session_id' = $1", sid) == 1
    await pool.execute("UPDATE jobs SET status='dead', attempts=3 WHERE payload->>'session_id' = $1", sid)
    rv = (await client.get(f"/api/sessions/{sid}/review", headers=R)).json()
    assert rv["evaluation"] == "failed"
    assert (await client.post(f"/api/sessions/{sid}/reevaluate", headers=R)).status_code == 200
    assert await pool.fetchval("SELECT status FROM jobs WHERE payload->>'session_id' = $1", sid) == "queued"


async def test_ops_endpoints(client):
    assert (await client.get("/healthz")).json()["db"] is True
    assert (await client.get("/metrics")).status_code == 401
    m = await client.get("/metrics", headers=R)
    assert m.status_code == 200 and "vi_" in m.text or m.text == "\n"
