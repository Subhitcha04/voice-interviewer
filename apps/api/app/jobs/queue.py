"""Postgres job queue (ADR D6): SELECT ... FOR UPDATE SKIP LOCKED + visibility timeout.

Swap for Redis Streams when job rate > ~200/s (not before).

PITFALL: a worker that crashes after claiming leaves status='running' with an expired
`locked_until`. claim() therefore treats expired 'running' rows as claimable, and first
dead-letters rows that already used all attempts, otherwise a poison job would loop forever.
"""
from __future__ import annotations

import json
from typing import Any

import asyncpg

_DEAD_LETTER = """
UPDATE jobs SET status = 'dead', finished_at = now(),
                last_error = coalesce(last_error, 'visibility timeout after max attempts')
 WHERE status = 'running' AND locked_until < now() AND attempts >= max_attempts
"""

_CLAIM = """
UPDATE jobs
   SET status = 'running', locked_by = $1,
       locked_until = now() + make_interval(secs => $2::double precision),
       attempts = attempts + 1
 WHERE id = (
        SELECT id FROM jobs
         WHERE (status = 'queued' OR (status = 'running' AND locked_until < now()))
           AND attempts < max_attempts
         ORDER BY created_at
         FOR UPDATE SKIP LOCKED
         LIMIT 1)
RETURNING id, kind, payload, attempts
"""


async def enqueue(conn: asyncpg.Connection, kind: str, payload: dict[str, Any], idempotency_key: str) -> bool:
    """True if newly enqueued, False if the idempotency_key already existed."""
    row = await conn.fetchval(
        """INSERT INTO jobs (kind, payload, idempotency_key) VALUES ($1, $2::jsonb, $3)
           ON CONFLICT (idempotency_key) DO NOTHING RETURNING id""",
        kind, json.dumps(payload), idempotency_key,
    )
    return row is not None


async def claim(conn: asyncpg.Connection, worker_id: str, visibility_s: float = 120.0) -> dict | None:
    await conn.execute(_DEAD_LETTER)
    row = await conn.fetchrow(_CLAIM, worker_id, visibility_s)
    if row is None:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"]) if isinstance(d["payload"], str) else d["payload"]
    return d


async def complete(conn: asyncpg.Connection, job_id, worker_id: str) -> bool:
    """Only the current lock holder can complete (a slow worker whose lock expired must not)."""
    return await conn.fetchval(
        """UPDATE jobs SET status = 'done', finished_at = now(), locked_until = NULL
            WHERE id = $1 AND locked_by = $2 AND status = 'running' RETURNING 1""",
        job_id, worker_id,
    ) is not None


async def fail(conn: asyncpg.Connection, job_id, worker_id: str, error: str) -> bool:
    """Back to queued until attempts run out, then dead."""
    return await conn.fetchval(
        """UPDATE jobs SET last_error = $3, locked_until = NULL,
                  status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'queued' END,
                  finished_at = CASE WHEN attempts >= max_attempts THEN now() END
            WHERE id = $1 AND locked_by = $2 AND status = 'running' RETURNING 1""",
        job_id, worker_id, error[:2000],
    ) is not None
