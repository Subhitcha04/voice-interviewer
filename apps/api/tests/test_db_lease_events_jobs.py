import asyncio
import uuid

import asyncpg
import pytest

from app.jobs import queue
from app.persistence import lease
from app.persistence.event_store import StaleLease, VersionConflict, append_event, events_after

pytestmark = pytest.mark.db


# ---------------- leases ----------------
async def test_two_instances_race_exactly_one_wins(pool, session_id):
    async def grab(owner):
        async with pool.acquire() as c:
            return await lease.acquire(c, session_id, owner, 15)

    results = await asyncio.gather(*[grab(f"pod-{i}") for i in range(8)])
    winners = [r for r in results if r is not None]
    assert len(winners) == 1 and winners[0] == 1


async def test_expired_lease_is_taken_over_and_epoch_increments(conn, session_id):
    e1 = await lease.acquire(conn, session_id, "pod-a", ttl_s=0.2)
    assert e1 == 1
    assert await lease.acquire(conn, session_id, "pod-b", 15) is None     # still live
    await asyncio.sleep(0.4)
    e2 = await lease.acquire(conn, session_id, "pod-b", 15)
    assert e2 == 2
    # zombie pod-a can neither renew nor release
    assert not await lease.renew(conn, session_id, "pod-a", e1)
    assert not await lease.release(conn, session_id, "pod-a", e1)


async def test_same_owner_reacquire_bumps_epoch_and_fences_old_handler(conn, session_id):
    e1 = await lease.acquire(conn, session_id, "pod-a", 15)
    e2 = await lease.acquire(conn, session_id, "pod-a", 15)   # browser reconnected to same pod
    assert e2 == e1 + 1
    assert not await lease.renew(conn, session_id, "pod-a", e1)  # stale epoch, same owner name
    assert await lease.renew(conn, session_id, "pod-a", e2)


async def test_release_lets_anyone_acquire(conn, session_id):
    e = await lease.acquire(conn, session_id, "pod-a", 15)
    assert await lease.release(conn, session_id, "pod-a", e)
    assert await lease.acquire(conn, session_id, "pod-b", 15) == e + 1


# ---------------- event store ----------------
async def test_seq_is_gapless_and_monotonic_under_concurrency(pool, session_id):
    async with pool.acquire() as c:
        epoch = await lease.acquire(c, session_id, "pod-a", 15)

    async def one(i):
        async with pool.acquire() as c:
            return await append_event(c, session_id=session_id, lease_epoch=epoch, type="T", payload={"i": i})

    seqs = await asyncio.gather(*[one(i) for i in range(40)])
    assert sorted(seqs) == list(range(1, 41))
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT last_seq FROM sessions WHERE id=$1", session_id) == 40


async def test_stale_epoch_write_rejected_and_leaves_no_trace(conn, session_id):
    e1 = await lease.acquire(conn, session_id, "pod-a", 0.2)
    await asyncio.sleep(0.4)
    e2 = await lease.acquire(conn, session_id, "pod-b", 15)
    with pytest.raises(StaleLease):
        await append_event(conn, session_id=session_id, lease_epoch=e1, type="ZOMBIE")
    assert await conn.fetchval("SELECT count(*) FROM conversation_events WHERE session_id=$1", session_id) == 0
    assert await conn.fetchval("SELECT last_seq FROM sessions WHERE id=$1", session_id) == 0
    await append_event(conn, session_id=session_id, lease_epoch=e2, type="OK")


async def test_client_event_id_is_idempotent(conn, session_id):
    e = await lease.acquire(conn, session_id, "pod-a", 15)
    cid = uuid.uuid4()
    s1 = await append_event(conn, session_id=session_id, lease_epoch=e, type="CLIENT", client_event_id=cid)
    s2 = await append_event(conn, session_id=session_id, lease_epoch=e, type="CLIENT", client_event_id=cid)
    assert s1 == s2 == 1
    assert await conn.fetchval("SELECT last_seq FROM sessions WHERE id=$1", session_id) == 1


async def test_concurrent_duplicate_client_event_id_collapses_to_one(pool, session_id):
    async with pool.acquire() as c:
        e = await lease.acquire(c, session_id, "pod-a", 15)
    cid = uuid.uuid4()

    async def send():
        async with pool.acquire() as c:
            return await append_event(c, session_id=session_id, lease_epoch=e, type="CLIENT", client_event_id=cid)

    seqs = await asyncio.gather(*[send() for _ in range(10)])
    assert len(set(seqs)) == 1
    async with pool.acquire() as c:
        assert await c.fetchval("SELECT count(*) FROM conversation_events WHERE session_id=$1", session_id) == 1
        assert await c.fetchval("SELECT last_seq FROM sessions WHERE id=$1", session_id) == 1  # no seq gap


async def test_state_update_is_atomic_with_event_and_version_checked(conn, session_id):
    e = await lease.acquire(conn, session_id, "pod-a", 15)
    await append_event(conn, session_id=session_id, lease_epoch=e, type="AGENT_DECISION",
                       state_update={"state": "PROBING", "probe_depth": 1, "coverage": {"api": 0.5}},
                       expected_version=0)
    row = await conn.fetchrow("SELECT state, probe_depth, coverage::text AS c, version FROM sessions WHERE id=$1", session_id)
    assert (row["state"], row["probe_depth"], row["version"]) == ("PROBING", 1, 1)
    assert '"api"' in row["c"]
    with pytest.raises(VersionConflict):
        await append_event(conn, session_id=session_id, lease_epoch=e, type="X", expected_version=0)
    # failed attempt rolled back completely
    assert await conn.fetchval("SELECT last_seq FROM sessions WHERE id=$1", session_id) == 1


async def test_state_update_rejects_unknown_columns(conn, session_id):
    e = await lease.acquire(conn, session_id, "pod-a", 15)
    with pytest.raises(ValueError):
        await append_event(conn, session_id=session_id, lease_epoch=e, type="X",
                           state_update={"lease_owner = 'me', org_id": "x"})


async def test_replay_after_seq(conn, session_id):
    e = await lease.acquire(conn, session_id, "pod-a", 15)
    for i in range(5):
        await append_event(conn, session_id=session_id, lease_epoch=e, type="E", payload={"i": i})
    ev = await events_after(conn, session_id, after_seq=3)
    assert [x["seq"] for x in ev] == [4, 5] and ev[0]["payload"] == {"i": 3}


# ---------------- constraints & triggers ----------------
async def test_only_one_active_session_per_invitation(conn, session_id):
    inv, org = await conn.fetchrow("SELECT invitation_id, org_id FROM sessions WHERE id=$1", session_id)
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute("INSERT INTO sessions (org_id, invitation_id) VALUES ($1,$2)", org, inv)
    await conn.execute("UPDATE sessions SET state='COMPLETED' WHERE id=$1", session_id)
    await conn.execute("INSERT INTO sessions (org_id, invitation_id) VALUES ($1,$2)", org, inv)  # now allowed


async def test_published_config_is_immutable(conn, session_id):
    cfg = await conn.fetchval(
        "SELECT i.config_id FROM sessions s JOIN invitations i ON i.id = s.invitation_id WHERE s.id=$1", session_id)
    with pytest.raises(asyncpg.RaiseError):
        await conn.execute("""UPDATE interview_configs SET config = '{"x":1}' WHERE id=$1""", cfg)


async def test_sealed_segments_and_consents_are_immutable(conn, session_id):
    org = await conn.fetchval("SELECT org_id FROM sessions WHERE id=$1", session_id)
    seg = await conn.fetchval(
        "INSERT INTO transcript_segments (session_id, org_id, speaker, text, start_ms, end_ms)"
        " VALUES ($1,$2,'candidate','hello there',0,1000) RETURNING id", session_id, org)
    await conn.execute("UPDATE transcript_segments SET text='hello again' WHERE id=$1", seg)  # unsealed: fine
    await conn.execute("UPDATE transcript_segments SET sealed=true WHERE id=$1", seg)
    with pytest.raises(asyncpg.RaiseError):
        await conn.execute("UPDATE transcript_segments SET text='tampered' WHERE id=$1", seg)
    with pytest.raises(asyncpg.RaiseError):
        await conn.execute("DELETE FROM transcript_segments WHERE id=$1", seg)

    await conn.execute(
        "INSERT INTO consents (session_id, org_id, disclosure_version, disclosure_text_hash, granted)"
        " VALUES ($1,$2,'v1','h',true)", session_id, org)
    with pytest.raises(asyncpg.RaiseError):
        await conn.execute("UPDATE consents SET granted=false WHERE session_id=$1", session_id)


async def test_one_agent_turn_per_answer(conn, session_id):
    org = await conn.fetchval("SELECT org_id FROM sessions WHERE id=$1", session_id)
    ans = await conn.fetchval("INSERT INTO answers (session_id, org_id, question_id) VALUES ($1,$2,'q1') RETURNING id", session_id, org)
    ins = "INSERT INTO agent_turns (session_id, org_id, responds_to_answer_id, action, utterance_id) VALUES ($1,$2,$3,'probe',$4)"
    await conn.execute(ins, session_id, org, ans, "u1")
    with pytest.raises(asyncpg.UniqueViolationError):
        await conn.execute(ins, session_id, org, ans, "u2")


async def test_schema_apply_is_idempotent(conn):
    from app.db.migrate import apply_schema
    await apply_schema(conn)
    await apply_schema(conn)


# ---------------- job queue ----------------
async def test_enqueue_idempotent(conn):
    key = f"eval:{uuid.uuid4()}:r1"
    assert await queue.enqueue(conn, "evaluate", {"s": 1}, key) is True
    assert await queue.enqueue(conn, "evaluate", {"s": 1}, key) is False


async def test_skip_locked_gives_each_worker_a_different_job(pool):
    await pool.execute("DELETE FROM jobs")
    async with pool.acquire() as c:
        for i in range(6):
            await queue.enqueue(c, "evaluate", {"i": i}, f"k-{uuid.uuid4()}")

    async def worker(n):
        async with pool.acquire() as c:
            return await queue.claim(c, f"w{n}")

    jobs = await asyncio.gather(*[worker(n) for n in range(6)])
    ids = [j["id"] for j in jobs if j]
    assert len(ids) == 6 and len(set(ids)) == 6


async def test_claim_skips_rows_locked_by_another_transaction(pool):
    """Deterministic SKIP LOCKED check: without it claim() would BLOCK on the locked row."""
    await pool.execute("DELETE FROM jobs")
    async with pool.acquire() as a, pool.acquire() as b:
        await queue.enqueue(a, "evaluate", {"n": 1}, f"k-{uuid.uuid4()}")
        await asyncio.sleep(0.01)
        await queue.enqueue(a, "evaluate", {"n": 2}, f"k-{uuid.uuid4()}")
        async with a.transaction():
            locked = await a.fetchval("SELECT id FROM jobs ORDER BY created_at FOR UPDATE LIMIT 1")
            j = await asyncio.wait_for(queue.claim(b, "w"), timeout=2)
            assert j is not None and j["id"] != locked and j["payload"] == {"n": 2}


async def test_crashed_worker_job_is_reclaimed_then_dead_lettered(pool):
    await pool.execute("DELETE FROM jobs")
    async with pool.acquire() as c:
        await queue.enqueue(c, "evaluate", {}, f"k-{uuid.uuid4()}")
        await pool.execute("UPDATE jobs SET max_attempts = 2")
        j1 = await queue.claim(c, "w1", visibility_s=0.1)     # w1 "crashes": never completes
        assert j1["attempts"] == 1
        assert await queue.claim(c, "w2") is None             # still locked
        await asyncio.sleep(0.3)
        j2 = await queue.claim(c, "w2", visibility_s=0.1)
        assert j2["id"] == j1["id"] and j2["attempts"] == 2
        assert not await queue.complete(c, j1["id"], "w1")    # w1 lost the lock; cannot complete
        await asyncio.sleep(0.3)
        assert await queue.claim(c, "w3") is None             # attempts exhausted
        assert await c.fetchval("SELECT status FROM jobs WHERE id=$1", j1["id"]) == "dead"


async def test_fail_requeues_until_attempts_exhausted(pool):
    await pool.execute("DELETE FROM jobs")
    async with pool.acquire() as c:
        await queue.enqueue(c, "evaluate", {}, f"k-{uuid.uuid4()}")
        statuses = []
        for _ in range(3):
            j = await queue.claim(c, "w1")
            assert j is not None
            await queue.fail(c, j["id"], "w1", "boom")
            statuses.append(await c.fetchval("SELECT status FROM jobs WHERE id=$1", j["id"]))
        assert statuses == ["queued", "queued", "dead"]
        assert await queue.claim(c, "w1") is None


async def test_complete_by_holder(pool):
    await pool.execute("DELETE FROM jobs")
    async with pool.acquire() as c:
        await queue.enqueue(c, "evaluate", {}, f"k-{uuid.uuid4()}")
        j = await queue.claim(c, "w1")
        assert await queue.complete(c, j["id"], "w1")
        assert await queue.claim(c, "w1") is None
