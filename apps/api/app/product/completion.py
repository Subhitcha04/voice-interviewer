"""What happens when an interview finishes, and the safety net for when that hook never ran."""
from __future__ import annotations

import logging
from uuid import UUID

import asyncpg

from app.jobs.eval_worker import enqueue_evaluation
from app.product.service import _j

log = logging.getLogger(__name__)


def _rv(snap) -> str:
    """Rubric version of a session snapshot. Sessions created outside the product flow (dev gateway, old rows) have none."""
    return (_j(snap) or {}).get("rubric_version") or "unversioned"


async def on_session_completed(pool: asyncpg.Pool, sid: str) -> None:
    """Stamp completed_at and enqueue ONE evaluation job (the idempotency key makes a second call a no-op)."""
    async with pool.acquire() as c:
        snap = await c.fetchval("UPDATE sessions SET completed_at = coalesce(completed_at, now()) WHERE id = $1 "
                                "RETURNING config_snapshot", UUID(sid))
        if snap is not None:
            await enqueue_evaluation(c, sid, _rv(snap))


async def sweep(pool: asyncpg.Pool) -> dict[str, int]:
    """Runs in the worker every ~30 s. (1) completed sessions with no report and no job (the gateway died between writing
    SESSION_COMPLETED and enqueueing); (2) interviews nobody came back to before their invitation expired."""
    async with pool.acquire() as c:
        rows = await c.fetch(
            """SELECT s.id, s.config_snapshot FROM sessions s
                WHERE s.state = 'COMPLETED' AND NOT EXISTS (SELECT 1 FROM evaluation_reports r WHERE r.session_id = s.id)
                LIMIT 200""")
        enq = 0
        for r in rows:
            try:                                            # one odd row must never stop the sweep for everybody else
                if await enqueue_evaluation(c, str(r["id"]), _rv(r["config_snapshot"])):
                    enq += 1
            except Exception:
                log.exception("sweep: could not enqueue session %s", r["id"])
        await c.execute("UPDATE sessions SET completed_at = now() WHERE state = 'COMPLETED' AND completed_at IS NULL")
        gone = await c.fetchval(
            """WITH x AS (UPDATE sessions s SET state = 'ABANDONED', lease_owner = NULL, lease_expires_at = NULL
                           FROM invitations i WHERE i.id = s.invitation_id AND i.expires_at < now()
                            AND s.state NOT IN ('COMPLETED','ABANDONED','CONSENT_DECLINED') RETURNING 1)
               SELECT count(*) FROM x""")
    return {"enqueued": enq, "abandoned": gone or 0}


async def requeue_dead(pool: asyncpg.Pool, org: UUID, sid: UUID) -> bool:
    """Recruiter pressed "retry evaluation" on a dead-lettered job."""
    row = await pool.fetchrow("SELECT config_snapshot FROM sessions WHERE id = $1 AND org_id = $2 AND state = 'COMPLETED'", sid, org)
    if row is None:
        return False
    key = f"evaluate_session:{sid}:{_rv(row['config_snapshot'])}"
    got = await pool.fetchval("UPDATE jobs SET status = 'queued', attempts = 0, locked_by = NULL, locked_until = NULL, last_error = NULL, "
                              "finished_at = NULL WHERE idempotency_key = $1 AND status = 'dead' RETURNING 1", key)
    return got is not None
