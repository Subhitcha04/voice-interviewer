"""One contract, two implementations: MemoryBackend (always) and PgBackend (needs TEST_DATABASE_URL).
Keeps the in-memory backend used by every gateway test honest about Postgres semantics."""
from __future__ import annotations

import pytest

from app.engine.ports import InterviewConfig, Question
from app.gateway.backends import MemoryBackend, PgBackend
from app.persistence.event_store import StaleLease

CFG = InterviewConfig(duration_s=600, weights={"a": 1.0},
                      questions=(Question("qa", "a", "Tell me about caching.", ("p1",)),))
SID_MEM = "00000000-0000-0000-0000-0000000000aa"


async def _contract(b, sid: str):
    e1 = await b.acquire(sid, "pod-a", 15)
    assert e1 is not None
    assert await b.acquire(sid, "pod-b", 15) is None                 # live lease held by another pod
    e2 = await b.acquire(sid, "pod-a", 15)                           # same owner re-acquires: bumps epoch
    assert e2 == e1 + 1
    assert await b.renew(sid, "pod-a", e2, 15) is True
    assert await b.renew(sid, "pod-a", e1, 15) is False             # stale epoch can not renew

    old, new = b.store(sid, e1), b.store(sid, e2)
    assert await b.load_resume(sid) is None                          # nothing written yet
    s1 = await new.append(type="SESSION_STARTED", payload={"x": 1}, generation_epoch=0,
                          state_update={"state": "ASKING_QUESTION", "current_question_id": "qa"})
    s2 = await new.append(type="AI_RESPONSE_STARTED", payload={}, generation_epoch=0)
    assert (s1, s2) == (1, 2)
    with pytest.raises(StaleLease):                                  # fenced writer writes NOTHING
        await old.append(type="ZOMBIE", payload={}, generation_epoch=0)
    evs = await new.events_after(0)
    assert [e["type"] for e in evs] == ["SESSION_STARTED", "AI_RESPONSE_STARTED"]
    assert [e["seq"] for e in await new.events_after(1)] == [2]
    r = await b.load_resume(sid)
    assert r is not None and r.current_question_id == "qa" and r.state == "ASKING_QUESTION"
    assert (await b.load_config(sid)).questions[0].id == "qa"
    await b.release(sid, "pod-a", e2)
    assert await b.acquire(sid, "pod-b", 15) is not None            # released lease is free


async def test_memory_backend_contract():
    await _contract(MemoryBackend(CFG), SID_MEM)


async def test_memory_lease_expiry_uses_injected_clock():
    t = [0.0]
    b = MemoryBackend(CFG, now=lambda: t[0])
    assert await b.acquire(SID_MEM, "pod-a", 15) == 1
    assert await b.acquire(SID_MEM, "pod-b", 15) is None
    t[0] = 16.0
    assert await b.acquire(SID_MEM, "pod-b", 15) == 2


@pytest.mark.db
async def test_pg_backend_contract(pool, session_id):
    async def loader(_sid):
        return CFG
    await _contract(PgBackend(pool, loader), str(session_id))
