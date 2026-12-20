"""Session backends: lease + fenced event store + resume state + config, behind one Protocol.

PgBackend is production (asyncpg, app.persistence.lease/event_store). MemoryBackend has the same
semantics (monotonic epoch, same-owner re-acquire bumps it, stale epoch -> StaleLease) so the gateway
acceptance tests and the S3 GATE script run with no database. Both are exercised by the same contract
tests (tests/test_gateway_backends.py) so the in-memory one can not drift from Postgres.
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from uuid import UUID

import asyncpg

from app.engine.ports import InterviewConfig, ResumeState, Store
from app.engine.runner import rebuild_state
from app.persistence import event_store, lease
from app.persistence.event_store import StaleLease


class SessionBackend(Protocol):
    async def acquire(self, sid: str, owner: str, ttl_s: float) -> int | None: ...
    async def renew(self, sid: str, owner: str, epoch: int, ttl_s: float) -> bool: ...
    async def release(self, sid: str, owner: str, epoch: int) -> None: ...
    def store(self, sid: str, epoch: int) -> Store: ...
    async def load_resume(self, sid: str) -> ResumeState | None: ...
    async def load_config(self, sid: str) -> InterviewConfig: ...


# ------------------------------------------------------------------------- Postgres
class _PgStore:
    def __init__(self, pool: asyncpg.Pool, sid: str, epoch: int):
        self._pool, self._sid, self._epoch = pool, UUID(sid), epoch

    async def append(self, *, type, payload, generation_epoch, state_update=None) -> int:
        async with self._pool.acquire() as c:
            return await event_store.append_event(
                c, session_id=self._sid, lease_epoch=self._epoch, type=type, payload=payload,
                generation_epoch=generation_epoch, state_update=state_update)

    async def events_after(self, after_seq: int) -> list[dict[str, Any]]:
        async with self._pool.acquire() as c:
            return await event_store.events_after(c, self._sid, after_seq)


class PgBackend:
    def __init__(self, pool: asyncpg.Pool, config_loader: Callable[[str], Awaitable[InterviewConfig]]):
        self._pool, self._config_loader = pool, config_loader

    async def acquire(self, sid, owner, ttl_s):
        async with self._pool.acquire() as c:
            return await lease.acquire(c, UUID(sid), owner, ttl_s)

    async def renew(self, sid, owner, epoch, ttl_s):
        async with self._pool.acquire() as c:
            return await lease.renew(c, UUID(sid), owner, epoch, ttl_s)

    async def release(self, sid, owner, epoch):
        async with self._pool.acquire() as c:
            await lease.release(c, UUID(sid), owner, epoch)

    def store(self, sid, epoch):
        return _PgStore(self._pool, sid, epoch)

    async def load_resume(self, sid):
        async with self._pool.acquire() as c:
            r = await c.fetchrow(
                "SELECT state, current_question_id, probe_depth, generation_epoch, time_used_ms, coverage, last_seq"
                " FROM sessions WHERE id = $1", UUID(sid))
        if r is None or r["last_seq"] == 0:
            return None
        import json
        cov = r["coverage"]
        cov = json.loads(cov) if isinstance(cov, str) else (cov or {})
        return ResumeState(
            state=r["state"], current_question_id=r["current_question_id"], probe_depth=r["probe_depth"] or 0,
            generation_epoch=r["generation_epoch"] or 0, time_used_ms=r["time_used_ms"] or 0, coverage=dict(cov))

    async def load_config(self, sid):
        return await self._config_loader(sid)


# ------------------------------------------------------------------------- in memory
class _MemStore:
    def __init__(self, backend: "MemoryBackend", sid: str, epoch: int):
        self._b, self._sid, self._epoch = backend, sid, epoch

    async def append(self, *, type, payload, generation_epoch, state_update=None) -> int:
        b = self._b
        if b._epoch.get(self._sid) != self._epoch:      # fenced: whole append is a no-op (like the SQL)
            raise StaleLease(f"epoch {self._epoch} != current {b._epoch.get(self._sid)}")
        ev = b.events.setdefault(self._sid, [])
        ev.append({
            "seq": len(ev) + 1, "type": type, "payload": payload, "generation_epoch": generation_epoch,
            "state_update": dict(state_update) if state_update else None, "lease_epoch": self._epoch})
        return len(ev)

    async def events_after(self, after_seq: int) -> list[dict[str, Any]]:
        return [dict(e) for e in self._b.events.get(self._sid, []) if e["seq"] > after_seq]


class MemoryBackend:
    def __init__(self, config: InterviewConfig, now: Callable[[], float] = time.monotonic):
        self._config = config
        self._now = now
        self.events: dict[str, list[dict[str, Any]]] = {}
        self._epoch: dict[str, int] = {}
        self._owner: dict[str, tuple[str, float]] = {}
        self.renews = 0

    async def acquire(self, sid, owner, ttl_s):
        cur = self._owner.get(sid)
        if cur is not None and cur[0] != owner and cur[1] > self._now():
            return None
        self._epoch[sid] = self._epoch.get(sid, 0) + 1
        self._owner[sid] = (owner, self._now() + ttl_s)
        return self._epoch[sid]

    async def renew(self, sid, owner, epoch, ttl_s):
        cur = self._owner.get(sid)
        if cur is None or cur[0] != owner or self._epoch.get(sid) != epoch:
            return False
        self.renews += 1
        self._owner[sid] = (owner, self._now() + ttl_s)
        return True

    async def release(self, sid, owner, epoch):
        cur = self._owner.get(sid)
        if cur is not None and cur[0] == owner and self._epoch.get(sid) == epoch:
            self._owner[sid] = (owner, 0.0)

    def store(self, sid, epoch):
        return _MemStore(self, sid, epoch)

    async def load_resume(self, sid):
        evs = self.events.get(sid)
        return rebuild_state(evs) if evs else None

    async def load_config(self, sid):
        return self._config
