"""Session ownership: Postgres lease + fencing epoch (ADR D11, Scenario F).

Every write by a session owner must carry `lease_epoch = :my_epoch` (see event_store).
A zombie pod that lost its lease keeps running for a moment, but every write it attempts
affects 0 rows, so it cannot corrupt the session.

PITFALL 1: time comes from the DATABASE (`now()`), never from the app clock. Two pods with
a 3 s clock skew would otherwise disagree about whether a lease expired.
PITFALL 2: renew() must check BOTH owner and epoch. Checking owner alone lets a pod that was
fenced out and then re-acquired by a new connection keep renewing a stale epoch.
DEVIATION from blueprint SQL: the same owner may re-acquire its own live lease (browser
reconnected to the same pod). That bumps the epoch, which fences the old connection handler.
"""
from __future__ import annotations

from uuid import UUID

import asyncpg

_ACQUIRE = """
UPDATE sessions
   SET lease_owner = $2,
       lease_epoch = lease_epoch + 1,
       lease_expires_at = now() + make_interval(secs => $3::double precision)
 WHERE id = $1
   AND (lease_owner IS NULL OR lease_expires_at < now() OR lease_owner = $2)
RETURNING lease_epoch
"""

_RENEW = """
UPDATE sessions
   SET lease_expires_at = now() + make_interval(secs => $4::double precision)
 WHERE id = $1 AND lease_owner = $2 AND lease_epoch = $3
RETURNING 1
"""

_RELEASE = """
UPDATE sessions
   SET lease_owner = NULL, lease_expires_at = NULL
 WHERE id = $1 AND lease_owner = $2 AND lease_epoch = $3
RETURNING 1
"""


async def acquire(conn: asyncpg.Connection, session_id: UUID, owner: str, ttl_s: float = 15.0) -> int | None:
    """Return the new fencing epoch, or None if another live owner holds the lease."""
    return await conn.fetchval(_ACQUIRE, session_id, owner, ttl_s)


async def renew(conn: asyncpg.Connection, session_id: UUID, owner: str, epoch: int, ttl_s: float = 15.0) -> bool:
    """False means we lost the lease: stop audio, close the socket with RECONNECT."""
    return await conn.fetchval(_RENEW, session_id, owner, epoch, ttl_s) is not None


async def release(conn: asyncpg.Connection, session_id: UUID, owner: str, epoch: int) -> bool:
    return await conn.fetchval(_RELEASE, session_id, owner, epoch) is not None
