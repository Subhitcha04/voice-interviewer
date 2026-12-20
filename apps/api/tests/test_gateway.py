"""S3 voice-gateway acceptance tests (BUILD_PLAN S3), driven in-process on one event loop.

The entry point under test is the real `ws_session` route handler; the socket is a FakeWebSocket
(tests/gateway_fakes.py), the backend is MemoryBackend (same contract as Postgres, see
test_gateway_backends.py), the provider side is a scripted voice. Time is compressed (RealClock speed),
so nothing here waits for a real-seconds interview.

Safety-critical tests name the mutation they were hand-checked against in their docstring.
"""
from __future__ import annotations

import asyncio
import dataclasses

import pytest

from app.gateway.protocol import CLOSE_AUTH, CLOSE_HANDSHAKE, CLOSE_IDLE, CLOSE_LEASE_LOST, CLOSE_MALFORMED, CLOSE_SLOW
from app.gateway.ws import ws_session
from tests.gateway_fakes import ANSWER, CONFIG, SID, FakeWebSocket, assert_no_leaks, make_deps, token, wait_until
from app.gateway.backends import MemoryBackend
from app.persistence.event_store import StaleLease


async def connect(deps, *, tok: str | None = None, after: int = 0, hello: bool = True, sid: str = SID):
    ws = FakeWebSocket(deps, token(sid) if tok is None else tok, sid)
    task = asyncio.create_task(ws_session(ws, sid), name="test-conn")
    if hello:
        ws.hello(after)
    return ws, task


async def answer_both(ws: FakeWebSocket, first_completed: int = 1) -> None:
    """Candidate speaks once the agent has finished each question."""
    await ws.wait_event("AI_RESPONSE_COMPLETED", first_completed)
    ws.audio()
    await ws.wait_event("AI_RESPONSE_COMPLETED", first_completed + 1)
    ws.audio()


# ================================================================== handshake + a whole interview
async def test_handshake_and_full_interview_over_the_gateway():
    deps = make_deps()
    ws, task = await connect(deps)
    await ws.wait_for(lambda: any(m["type"] == "ready" for m in ws.json_msgs()))
    ready = next(m for m in ws.json_msgs() if m["type"] == "ready")
    assert ready["lease_epoch"] == 1 and ready["resumed"] is False and ready["sample_rate"] == 16000

    await answer_both(ws)
    await asyncio.wait_for(task, 10)

    types = ws.event_types()
    assert types[0] == "SESSION_STARTED" and types[-1] == "SESSION_COMPLETED"
    seqs = [e["seq"] for e in ws.events()]
    assert seqs == list(range(1, len(seqs) + 1))                       # gapless, in order
    assert any(k == "bytes" for k, _ in ws.sent)                       # agent audio reached the client
    assert all(len(b) % 2 == 0 for k, b in ws.sent if k == "bytes")
    roles = {m["role"] for m in ws.json_msgs() if m["type"] == "caption"}
    assert roles == {"agent", "candidate"}
    assert ws.closed == (1000, "completed")
    assert [m["state"] for m in ws.json_msgs() if m["type"] == "agent_state"][-1] == "completed"
    assert deps.voices[0].closed and deps.voices[0].session.closed     # provider sockets closed in finally
    assert deps.registry == {}
    await assert_no_leaks()


# ================================================================== resume after disconnect
async def test_resume_after_disconnect_replays_exactly_the_missed_events():
    deps = make_deps(scripts=[[], [ANSWER, ANSWER]])
    ws1, t1 = await connect(deps)
    await ws1.wait_event("AI_RESPONSE_COMPLETED", 1)
    seen = [e["seq"] for e in ws1.events()]
    last_seen = seen[1]                                                # the client only applied 2 events
    ws1.leave()                                                         # network drop
    await asyncio.wait_for(t1, 5)
    persisted = [e["type"] for e in deps.backend.events[SID]]
    assert "CONNECTION_LOST" in persisted and "SESSION_PAUSED" in persisted   # pause is DURABLE
    n_before = len(persisted)

    ws2, t2 = await connect(deps, after=last_seen)
    await ws2.wait_for(lambda: any(m["type"] == "replay" for m in ws2.json_msgs()))
    ready = next(m for m in ws2.json_msgs() if m["type"] == "ready")
    replay = next(m for m in ws2.json_msgs() if m["type"] == "replay")
    assert ready["resumed"] is True and ready["lease_epoch"] == 2      # re-acquire bumps the fencing epoch
    assert [e["seq"] for e in replay["events"]] == list(range(last_seen + 1, n_before + 1))
    await ws2.wait_event("SESSION_RESUMED")
    await answer_both(ws2, first_completed=1)                          # q1 is asked again after resume
    await asyncio.wait_for(t2, 10)
    assert ws2.event_types()[-1] == "SESSION_COMPLETED"
    seqs = [e["seq"] for e in deps.backend.events[SID]]
    assert [e["seq"] for e in deps.backend.events[SID]] == list(range(1, len(seqs) + 1))
    await assert_no_leaks()


async def test_disconnect_releases_the_lease_so_any_pod_can_resume_at_once():
    """A reconnect may land on another pod (or after a redeploy). The pause is durable, so the lease is released, not held;
    the fencing epoch (not a hold window) is what keeps a zombie from writing. Mutation: renew(hold) instead of release ->
    the other owner cannot acquire."""
    t = [100.0]
    backend = MemoryBackend(CONFIG, now=lambda: t[0])
    deps = make_deps(backend=backend, scripts=[[]])
    ws, task = await connect(deps)
    await ws.wait_event("AI_RESPONSE_COMPLETED")
    old_epoch = backend._epoch[SID]
    ws.leave()
    await asyncio.wait_for(task, 5)
    new_epoch = await backend.acquire(SID, "another-pod", 15)
    assert new_epoch is not None and new_epoch > old_epoch
    with pytest.raises(StaleLease):                                      # the old owner's store is fenced out
        await backend.store(SID, old_epoch).append(type="X", payload={}, generation_epoch=0)
    await assert_no_leaks()


# ================================================================== fencing
async def test_second_connection_fences_the_first():
    """Mutation-checked: remove `await old.kick()` in ws_session -> both connections stay live and
    write under different epochs, so the 'taken over' and epoch-ordering assertions fail.
    Mutation 2: make _MemStore.append ignore the epoch -> the epoch-ordering assertion fails."""
    deps = make_deps(scripts=[[], []])
    ws1, t1 = await connect(deps)
    await ws1.wait_event("AI_RESPONSE_COMPLETED", 1)
    ws2, t2 = await connect(deps, after=0)
    await asyncio.wait_for(t1, 5)
    assert ws1.closed is not None and ws1.closed[0] == CLOSE_LEASE_LOST
    assert any(m["type"] == "session_taken_over" for m in ws1.json_msgs())
    await ws2.wait_for(lambda: any(m["type"] == "ready" for m in ws2.json_msgs()))
    assert next(m for m in ws2.json_msgs() if m["type"] == "ready")["lease_epoch"] == 2
    await ws2.wait_event("SESSION_RESUMED")
    epochs = [e["lease_epoch"] for e in deps.backend.events[SID]]
    assert epochs == sorted(epochs), epochs                             # the old epoch never writes after the new
    ws2.leave()
    await asyncio.wait_for(t2, 5)
    await assert_no_leaks()


QUIET = dataclasses.replace(CONFIG, nudge_1_ms=10**9, nudge_2_ms=10**9, no_answer_ms=10**9)  # runner idle: no writes


async def test_lease_lost_to_another_instance_closes_4001_and_stops_writing():
    """The runner is idle (no writes), so only the RENEWER can notice the takeover.
    Mutation-checked: make the renewer ignore a False result -> the socket stays open and wait_for times out."""
    deps = make_deps(backend=MemoryBackend(QUIET), scripts=[[]])
    ws, task = await connect(deps)
    await ws.wait_event("AI_RESPONSE_COMPLETED")
    deps.backend._epoch[SID] += 1                                       # another pod took the lease
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_LEASE_LOST
    n = len(deps.backend.events[SID])
    await asyncio.sleep(0.1)
    assert len(deps.backend.events[SID]) == n                           # the zombie writes nothing
    await assert_no_leaks()


async def test_zombie_runner_is_fenced_by_the_epoch_even_if_the_renewer_is_slow():
    """Second line of defence: renewer disabled, the old epoch's runner tries to write (silence nudge)
    and the fenced append writes NOTHING, then the connection closes 4001.
    Mutation-checked: make _MemStore.append ignore the epoch -> events keep growing and the assertion fails."""
    deps = make_deps(scripts=[[]], lease_renew_s=3600.0)
    ws, task = await connect(deps)
    await ws.wait_event("AI_RESPONSE_COMPLETED")
    before = len(deps.backend.events[SID])
    deps.backend._epoch[SID] += 1
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_LEASE_LOST
    assert len(deps.backend.events[SID]) == before
    assert all(e["lease_epoch"] == 1 for e in deps.backend.events[SID])
    await assert_no_leaks()


async def test_lease_held_by_another_live_owner_is_refused():
    deps = make_deps(scripts=[[]])
    await deps.backend.acquire(SID, "other-pod", 60)
    ws, task = await connect(deps)
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_LEASE_LOST
    assert deps.voices == []                                            # we never opened provider sockets
    await assert_no_leaks()


# ================================================================== backpressure
async def test_slow_client_does_not_stall_the_engine():
    """The client never reads (every send blocks). The interview still runs to completion and persists
    every event: the engine only ever does non-blocking puts into the Outbox.
    Mutation-checked: make _BroadcastStore.append wait until the Outbox has drained -> times out."""
    deps = make_deps()
    ws, task = await connect(deps)
    ws.block_sends = True
    backend = deps.backend
    types = lambda: [e["type"] for e in backend.events.get(SID, [])]  # noqa: E731
    await wait_until(lambda: types().count("AI_RESPONSE_COMPLETED") >= 1)
    ws.audio()
    await wait_until(lambda: types().count("AI_RESPONSE_COMPLETED") >= 2)
    ws.audio()
    await wait_until(lambda: "SESSION_COMPLETED" in types())
    ws.block_sends = False
    await asyncio.wait_for(task, 10)
    assert ws.closed is not None and ws.closed[0] == 1000
    await assert_no_leaks()


async def test_client_that_falls_too_far_behind_is_closed_4429_and_can_resume():
    deps = make_deps(scripts=[[]], outbox_max_items=4)
    ws, task = await connect(deps)
    ws.block_sends = True
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_SLOW
    assert "SESSION_PAUSED" in [e["type"] for e in deps.backend.events[SID]]   # nothing lost, resumable
    await assert_no_leaks()


# ================================================================== malformed input
@pytest.mark.parametrize(
    "send",
    [
        lambda ws: ws.audio(b"\x00"),                                  # odd byte count: not PCM16
        lambda ws: ws.audio(b"\x00" * 40_000),                         # oversized
        lambda ws: ws.audio(b""),                                      # empty
        lambda ws: ws.say_raw("not json"),
        lambda ws: ws.say_raw('{"type":"mystery"}'),
        lambda ws: ws.say({"type": "hello", "resume_after_seq": 0, "sample_rate": 16000}),   # second hello
        lambda ws: ws.say({"type": "barge_in", "played_ms": -1}),
    ],
)
async def test_malformed_frames_close_4400_and_persist_the_pause(send):
    """Mutation-checked: swallow ProtocolError in _receiver (`continue`) -> the socket never closes."""
    deps = make_deps(scripts=[[]])
    ws, task = await connect(deps)
    await ws.wait_event("AI_RESPONSE_COMPLETED")
    send(ws)
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_MALFORMED
    assert "SESSION_PAUSED" in [e["type"] for e in deps.backend.events[SID]]
    await assert_no_leaks()


async def test_audio_or_garbage_before_hello_is_rejected():
    for first in (lambda ws: ws.audio(), lambda ws: ws.say_raw("{"), lambda ws: ws.say({"type": "heartbeat", "client_ts": 1, "last_seq": 0})):
        deps = make_deps(scripts=[[]])
        ws, task = await connect(deps, hello=False)
        first(ws)
        await asyncio.wait_for(task, 5)
        assert ws.closed is not None and ws.closed[0] == CLOSE_MALFORMED
        assert deps.voices == [] and SID not in deps.backend.events      # nothing started, nothing written
    await assert_no_leaks()


async def test_no_hello_times_out_4408():
    deps = make_deps(scripts=[[]], handshake_timeout_s=0.05)
    ws, task = await connect(deps, hello=False)
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_HANDSHAKE
    await assert_no_leaks()


# ================================================================== auth
@pytest.mark.parametrize("kind", ["expired", "other_session", "missing", "tampered", "bad_uuid"])
async def test_bad_tokens_are_refused_4002_before_anything_starts(kind):
    """Mutation-checked: skip verify_token in ws_session -> every case here is accepted."""
    deps = make_deps(scripts=[[]])
    sid, tok = SID, token()
    if kind == "expired":
        tok = token(ttl=30, now=1.0)
    elif kind == "other_session":
        tok = token("99999999-9999-9999-9999-999999999999")
    elif kind == "missing":
        tok = ""
    elif kind == "tampered":
        tok = tok[:-3] + ("AAA" if not tok.endswith("AAA") else "BBB")
    elif kind == "bad_uuid":
        sid = "not-a-uuid"
        tok = token("not-a-uuid")
    ws, task = await connect(deps, tok=tok, sid=sid)
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_AUTH
    assert deps.voices == [] and deps.backend.events == {}
    await assert_no_leaks()


async def test_gateway_not_configured_closes_4503():
    ws = FakeWebSocket(None)
    await asyncio.wait_for(ws_session(ws, SID), 5)
    assert ws.closed is not None and ws.closed[0] == 4503


# ================================================================== liveness
async def test_idle_connection_is_closed_and_paused():
    deps = make_deps(scripts=[[]], idle_timeout_s=0.1)
    ws, task = await connect(deps)
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_IDLE
    assert "SESSION_PAUSED" in [e["type"] for e in deps.backend.events[SID]]
    await assert_no_leaks()


async def test_heartbeats_keep_the_connection_alive_and_are_acked():
    deps = make_deps(scripts=[[]], idle_timeout_s=0.1)
    ws, task = await connect(deps)
    for i in range(6):
        ws.say({"type": "heartbeat", "client_ts": float(i), "last_seq": 0})
        await asyncio.sleep(0.04)
    assert not task.done()                                               # 0.24 s > 0.1 s idle window, still alive
    acks = [m for m in ws.json_msgs() if m["type"] == "heartbeat_ack"]
    assert len(acks) == 6 and acks[3]["client_ts"] == 3.0 and "server_ts" in acks[3]
    ws.leave()
    await asyncio.wait_for(task, 5)
    await assert_no_leaks()


async def test_lease_is_renewed_while_connected():
    deps = make_deps(scripts=[[]])
    ws, task = await connect(deps)
    await wait_until(lambda: deps.backend.renews >= 3)
    ws.leave()
    await asyncio.wait_for(task, 5)
    await assert_no_leaks()


# ================================================================== barge-in is advisory
async def test_client_barge_in_is_telemetry_not_a_decision():
    deps = make_deps(scripts=[[]])
    ws, task = await connect(deps)
    await ws.wait_event("AI_RESPONSE_COMPLETED")
    ws.say({"type": "barge_in", "played_ms": 500})
    ws.say({"type": "playback_position", "played_ms": 900})
    await wait_until(lambda: deps.registry[SID].client_played_ms == 900)
    assert deps.registry[SID].client_barge_ins == 1
    assert "INTERRUPTED" not in ws.event_types() and not task.done()     # code decides, not the client
    ws.leave()
    await asyncio.wait_for(task, 5)
    await assert_no_leaks()


# ================================================================== review fixes
async def test_close_reason_never_exceeds_the_websocket_limit():
    """Mutation-checked: drop the reason truncation in Connection.run -> FakeWebSocket (like a real server) refuses the close."""
    deps = make_deps(scripts=[[]])
    ws, task = await connect(deps, hello=False)
    extra = {f"k{i}_" + "x" * 8: 1 for i in range(14)}
    ws.say({"type": "hello", "resume_after_seq": 0, "sample_rate": 16000, **extra})
    await asyncio.wait_for(task, 5)
    assert ws.closed is not None and ws.closed[0] == CLOSE_MALFORMED and len(ws.closed[1].encode()) <= 123
    await assert_no_leaks()


class _SlowReleaseBackend(MemoryBackend):
    """Like Postgres: release() really suspends, so the sender gets to start sending before teardown."""

    async def release(self, sid, owner, epoch):
        await asyncio.sleep(0.05)
        await super().release(sid, owner, epoch)


async def test_final_control_message_survives_a_cancel_mid_send():
    """`session_completed` is queued, release() yields, the sender starts a (slow) send, teardown cancels it.
    The message must still reach the client. Mutation-checked: stop re-sending `_inflight` in _drain_control."""
    deps = make_deps(backend=_SlowReleaseBackend(CONFIG))
    ws, task = await connect(deps)
    ws.slow_types = {"session_completed"}
    await answer_both(ws)
    await asyncio.wait_for(task, 10)
    assert any(m["type"] == "session_completed" for m in ws.json_msgs())
    assert ws.closed == (1000, "completed")
    await assert_no_leaks()


async def test_kick_during_the_handshake_still_says_taken_over():
    deps = make_deps(scripts=[[], []])
    ws1, t1 = await connect(deps, hello=False)           # tab A: connected, hello not sent yet
    await asyncio.sleep(0.02)
    ws2, t2 = await connect(deps)                        # tab B takes over
    await asyncio.wait_for(t1, 5)
    assert ws1.closed is not None and ws1.closed[0] == CLOSE_LEASE_LOST
    assert any(m["type"] == "session_taken_over" for m in ws1.json_msgs())
    await ws2.wait_for(lambda: any(m["type"] == "ready" for m in ws2.json_msgs()))
    ws2.leave()
    await asyncio.wait_for(t2, 5)
    await assert_no_leaks()


class _HangingLlm:
    async def judge(self, req, *, timeout_ms: float):
        await asyncio.sleep(3600)


async def test_disconnect_during_a_slow_llm_call_still_persists_the_pause():
    """The runner is inside the LLM call and never reaches next_within, so it can not pause itself.
    The gateway must write CONNECTION_LOST + SESSION_PAUSED. Mutation-checked: remove _ensure_paused."""
    deps = make_deps(scripts=[[ANSWER]], llm=_HangingLlm(), teardown_timeout_s=0.2)
    ws, task = await connect(deps)
    await ws.wait_event("AI_RESPONSE_COMPLETED")
    ws.audio()
    await wait_until(lambda: "ANSWER_COMMITTED" in [e["type"] for e in deps.backend.events[SID]])
    ws.leave()
    await asyncio.wait_for(task, 5)
    evs = deps.backend.events[SID]
    assert [e["type"] for e in evs[-2:]] == ["CONNECTION_LOST", "SESSION_PAUSED"]
    assert evs[-1]["state_update"]["state"] == "PAUSED"
    # ...and a reconnect resumes from it
    ws2, t2 = await connect(deps)
    await ws2.wait_event("SESSION_RESUMED")
    ws2.leave()
    await asyncio.wait_for(t2, 5)
    await assert_no_leaks()


async def test_replay_is_sliced_into_bounded_messages():
    deps = make_deps(scripts=[[]])
    store = deps.backend.store(SID, await deps.backend.acquire(SID, "seed", 0.0) or 1)
    for i in range(250):
        await store.append(type="SPEECH_STARTED", payload={"i": i}, generation_epoch=0)
    deps.backend._owner.pop(SID)
    ws, task = await connect(deps)
    await ws.wait_for(lambda: sum(len(m["events"]) for m in ws.json_msgs() if m["type"] == "replay") >= 250)
    assert all(len(m["events"]) <= 100 for m in ws.json_msgs() if m["type"] == "replay")
    ws.leave()
    await asyncio.wait_for(task, 5)
    await assert_no_leaks()
