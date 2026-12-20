"""S6: queue + Postgres behaviour of the evaluation worker (needs TEST_DATABASE_URL)."""
from __future__ import annotations

import json

import pytest

from app.jobs import queue
from app.jobs.eval_worker import PgEvalStore, enqueue_evaluation, run_once
from tests.eval_fakes import events, good_evaluator, snapshot

pytestmark = pytest.mark.db


async def seed(pool, sid, evts=None, snap=None):
    async with pool.acquire() as c:
        await c.execute("UPDATE sessions SET config_snapshot = $2::jsonb WHERE id = $1", sid,
                        json.dumps(snap or snapshot()))
        await c.execute("DELETE FROM conversation_events WHERE session_id = $1", sid)
        for e in evts or events():
            await c.execute("INSERT INTO conversation_events (session_id, seq, type, payload) VALUES ($1,$2,$3,$4::jsonb)",
                            sid, e["seq"], e["type"], json.dumps(e["payload"]))


async def reports(pool, sid):
    return await pool.fetch("SELECT * FROM evaluation_reports WHERE session_id = $1", sid)


async def test_enqueue_is_idempotent(pool, session_id):
    async with pool.acquire() as c:
        assert await enqueue_evaluation(c, str(session_id), "r1") is True
        assert await enqueue_evaluation(c, str(session_id), "r1") is False
        assert await enqueue_evaluation(c, str(session_id), "r2") is True   # a new rubric is a new job


async def test_job_runs_end_to_end_and_rerun_is_a_noop(pool, session_id):
    await seed(pool, session_id)
    async with pool.acquire() as c:
        await c.execute("DELETE FROM jobs")
        await enqueue_evaluation(c, str(session_id), "r1")
    store, ev = PgEvalStore(pool), good_evaluator()
    assert await run_once(pool, "w1", store, ev) == "done"
    rows = await reports(pool, session_id)
    assert len(rows) == 1 and json.loads(rows[0]["report"])["session_id"] == str(session_id)
    calls = len(ev.extract_calls) + len(ev.score_calls)

    # same session, same rubric, enqueued again under a different key (e.g. a manual re-trigger)
    async with pool.acquire() as c:
        await queue.enqueue(c, "evaluate_session", {"session_id": str(session_id), "rubric_version": "r1"}, "manual-retrigger")
    assert await run_once(pool, "w1", store, ev) == "skipped"
    assert len(ev.extract_calls) + len(ev.score_calls) == calls
    assert len(await reports(pool, session_id)) == 1


async def test_race_between_two_savers_keeps_the_first_report_and_its_human_decision(pool, session_id):
    await seed(pool, session_id)
    store, ev = PgEvalStore(pool), good_evaluator()
    from app.evaluation.pipeline import evaluate
    from app.evaluation.transcript import EvalConfig
    r = await evaluate(session_id=str(session_id), events=events(), cfg=EvalConfig.model_validate(snapshot()), evaluator=ev)
    assert await store.save_report(r) is True
    await pool.execute("UPDATE evaluation_reports SET human_decision = 'advance' WHERE session_id = $1", session_id)
    assert await store.save_report(r) is False
    assert (await reports(pool, session_id))[0]["human_decision"] == "advance"


async def test_partial_failure_requeues_and_writes_no_report(pool, session_id):
    await seed(pool, session_id)
    async with pool.acquire() as c:
        await c.execute("DELETE FROM jobs")
        await enqueue_evaluation(c, str(session_id), "r1")
    ev = good_evaluator()
    ev.score_fn["obs"] = lambda label, e: None
    assert await run_once(pool, "w1", PgEvalStore(pool), ev) == "failed"
    assert await reports(pool, session_id) == []
    job = await pool.fetchrow("SELECT status, attempts FROM jobs WHERE idempotency_key = $1", f"evaluate_session:{session_id}:r1")
    assert job["status"] == "queued" and job["attempts"] == 1
    assert await run_once(pool, "w1", PgEvalStore(pool), good_evaluator()) == "done"   # healthy retry succeeds


async def test_poison_job_is_dead_lettered_and_never_loops(pool, session_id):
    await seed(pool, session_id, snap={"rubric_version": "r1"})   # config can never validate
    async with pool.acquire() as c:
        await c.execute("DELETE FROM jobs")
        await enqueue_evaluation(c, str(session_id), "r1")
    ev = good_evaluator()
    outcomes = [await run_once(pool, "w1", PgEvalStore(pool), ev) for _ in range(5)]
    assert outcomes == ["failed", "failed", "failed", None, None]
    job = await pool.fetchrow("SELECT status, attempts, last_error FROM jobs WHERE idempotency_key = $1", f"evaluate_session:{session_id}:r1")
    assert job["status"] == "dead" and job["attempts"] == 3 and job["last_error"]
    assert "input_value" not in job["last_error"] and "r1" not in job["last_error"]   # no payload text in the DB error
    assert not ev.extract_calls and await reports(pool, session_id) == []
