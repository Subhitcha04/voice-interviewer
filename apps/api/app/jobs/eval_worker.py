"""Evaluation job (BUILD_PLAN S6): load events -> evaluate -> publish ONE report, idempotently.

Idempotency is layered, on purpose:
  1. enqueue key ``evaluate_session:<session>:<rubric_version>`` (no duplicate jobs);
  2. the worker skips, with ZERO LLM calls, if a report for (session, rubric_version) exists;
  3. the INSERT is ``ON CONFLICT DO NOTHING``, so two racing workers cannot overwrite a report
     (and therefore never a human decision stored on it).

Failure: anything raised (LLM outage -> EvaluationIncomplete, bad config, session not finished)
makes ``queue.fail`` requeue the job; after ``max_attempts`` it is dead-lettered (poison job).
No report row is written unless the whole pipeline succeeded.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Protocol
from uuid import UUID

import asyncpg

from app.evaluation.pipeline import EvaluationIncomplete, EvaluatorPort, evaluate
from app.evaluation.report import Report
from app.evaluation.transcript import EvalConfig
from app.jobs import queue

log = logging.getLogger(__name__)
KIND = "evaluate_session"
VISIBILITY_S = 600.0   # one evaluation = several sequential LLM calls; the default 120 s would re-claim it mid-run


class EvalStore(Protocol):
    async def report_exists(self, session_id: str, rubric_version: str) -> bool: ...
    async def load(self, session_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """(events ordered by seq, config_snapshot)"""
        ...
    async def save_report(self, report: Report) -> bool:
        """True if stored, False if a report for (session, rubric_version) already existed."""
        ...


class MemoryEvalStore:
    def __init__(self, events: dict[str, list[dict]], configs: dict[str, dict]) -> None:
        self.events, self.configs = events, configs
        self.reports: dict[tuple[str, str], Report] = {}

    async def report_exists(self, session_id: str, rubric_version: str) -> bool:
        return (session_id, rubric_version) in self.reports

    async def load(self, session_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return list(self.events[session_id]), dict(self.configs[session_id])

    async def save_report(self, report: Report) -> bool:
        key = (report.session_id, report.rubric_version)
        if key in self.reports:
            return False
        self.reports[key] = report
        return True


class PgEvalStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def report_exists(self, session_id: str, rubric_version: str) -> bool:
        return bool(await self.pool.fetchval(
            "SELECT 1 FROM evaluation_reports WHERE session_id = $1 AND rubric_version = $2",
            UUID(session_id), rubric_version))

    async def load(self, session_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        sid = UUID(session_id)
        snap = await self.pool.fetchval("SELECT config_snapshot FROM sessions WHERE id = $1", sid)
        if snap is None:
            raise LookupError(f"no such session {session_id}")
        rows = await self.pool.fetch(
            "SELECT seq, type, payload FROM conversation_events WHERE session_id = $1 ORDER BY seq", sid)
        j = lambda v: json.loads(v) if isinstance(v, str) else v  # noqa: E731
        return [{"seq": r["seq"], "type": r["type"], "payload": j(r["payload"])} for r in rows], j(snap)

    async def save_report(self, report: Report) -> bool:
        sid = UUID(report.session_id)
        org = await self.pool.fetchval("SELECT org_id FROM sessions WHERE id = $1", sid)
        got = await self.pool.fetchval(
            """INSERT INTO evaluation_reports (session_id, org_id, rubric_version, prompt_version, report)
               VALUES ($1, $2, $3, $4, $5::jsonb)
               ON CONFLICT (session_id, rubric_version) DO NOTHING RETURNING 1""",
            sid, org, report.rubric_version, report.prompt_version, report.model_dump_json())
        return got is not None


async def enqueue_evaluation(conn: asyncpg.Connection, session_id: str, rubric_version: str) -> bool:
    return await queue.enqueue(conn, KIND, {"session_id": session_id, "rubric_version": rubric_version},
                               f"{KIND}:{session_id}:{rubric_version}")


async def process_job(payload: dict[str, Any], store: EvalStore, evaluator: EvaluatorPort) -> str:
    """-> "done" | "skipped". Raises on anything that must retry."""
    sid, rv = payload["session_id"], payload["rubric_version"]
    if await store.report_exists(sid, rv):
        return "skipped"
    events, snapshot = await store.load(sid)
    if not any(e["type"] == "SESSION_COMPLETED" for e in events):
        raise ValueError("session has no SESSION_COMPLETED event; not evaluating a partial interview")
    cfg = EvalConfig.model_validate(snapshot)
    if cfg.rubric_version != rv:
        raise ValueError(f"job rubric_version {rv!r} != config snapshot {cfg.rubric_version!r}")
    report = await evaluate(session_id=sid, events=events, cfg=cfg, evaluator=evaluator,
                            modality=str(snapshot.get("modality", "voice")))
    await store.save_report(report)
    return "done"


def _safe_error(e: Exception) -> str:
    """Text for jobs.last_error. Pydantic errors embed input values (transcript/LLM text), so only
    exceptions whose message WE wrote may carry their message."""
    if type(e) in (EvaluationIncomplete, ValueError, LookupError):
        return f"{type(e).__name__}: {str(e)[:300]}"
    return type(e).__name__


async def run_once(pool: asyncpg.Pool, worker_id: str, store: EvalStore, evaluator: EvaluatorPort) -> str | None:
    """Claim and run one evaluation job. None if the queue had nothing for us."""
    async with pool.acquire() as c:
        job = await queue.claim(c, worker_id, VISIBILITY_S)
    if job is None:
        return None
    # The connection is NOT held across the LLM calls.
    try:
        if job["kind"] != KIND:
            raise ValueError(f"unexpected job kind {job['kind']!r}")
        outcome = await process_job(job["payload"], store, evaluator)
    except Exception as e:  # noqa: BLE001 - any failure requeues; the error text carries no transcript
        log.warning("evaluation job %s failed: %s", job["id"], type(e).__name__)
        async with pool.acquire() as c:
            await queue.fail(c, job["id"], worker_id, _safe_error(e))
        return "failed"
    async with pool.acquire() as c:
        await queue.complete(c, job["id"], worker_id)
    return outcome
