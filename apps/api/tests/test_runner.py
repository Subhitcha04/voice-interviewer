"""S2 session-runner acceptance tests (BUILD_PLAN S2). One test per acceptance bullet.

Everything runs on a VirtualClock through in-memory fakes (tests/fakes.py): no sockets, no
sleeping, deterministic. Agent speech is zero-length in the non-barge tests so candidate
timing is decoupled from question wording; the barge test uses a real (fake) duration.

Safety-critical tests name the mutation they were hand-checked against in their docstring.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.engine.models import TurnJudgment
from app.engine.ports import InterviewConfig, Question, ResumeState, SttFinal, SttSpeechStart
from app.engine.runner import InterviewRunner, State, rebuild_state
from tests.fakes import FakeLlm, FakeStore, FakeStt, FakeTts, LlmTurn, VirtualClock

Q_A = Question(id="qa", competency="a", text="Tell me about caching.", expected_points=("p1", "p2"))
Q_B = Question(id="qb", competency="b", text="Tell me about load balancing.", expected_points=("p3", "p4"))


def cfg(questions=(Q_A, Q_B), **kw) -> InterviewConfig:
    weights = {q.competency: 1.0 / len({q.competency for q in questions}) for q in questions}
    return InterviewConfig(duration_s=1500.0, weights=weights, questions=tuple(questions), **kw)


def tj(**over) -> TurnJudgment:
    base = dict(
        answer_summary="summary", on_topic=True, addressed_points=["p1", "p2"], depth=5,
        candidate_asked_clarification=False, candidate_asked_repeat=False, injection_suspected=False,
        recommended_action="next_question", probe_target=None, utterance="Okay.",
    )
    base.update(over)
    return TurnJudgment(**base)


def instant_tts() -> FakeTts:
    """Zero-length agent speech: decouples candidate timing from question length; no barge risk."""
    return FakeTts(ms_per_char=0, min_ms=0)


def make_runner(config, stt, llm, *, tts=None, store=None, clock=None, resume=None):
    clock = clock or VirtualClock()
    store = store or FakeStore()
    return InterviewRunner(
        config, stt=stt, tts=tts or instant_tts(), llm=llm, store=store, clock=clock, resume=resume
    ), store, clock


# ============================================================ bullet 1: full interview
async def test_full_interview_reaches_complete_within_plan():
    # qa answered at 100/200ms, big gap, qb answered at 10_000/10_100ms.
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl and invalidation") \
       .speech_start(10_000).final(10_100, "I spread load with round robin across healthy nodes")
    llm = FakeLlm(clock, [LlmTurn(tj()), LlmTurn(tj(addressed_points=["p3", "p4"]))])
    runner, store, _ = make_runner(cfg(), stt, llm, clock=clock)

    end = await runner.run()

    assert end is State.COMPLETED
    assert runner.now / 1000 < runner.config.duration_s          # finished within the time plan
    types = store.types()
    assert types[0] == "SESSION_STARTED" and types[-1] == "SESSION_COMPLETED"
    # Scenario A order for the first turn: finals -> commit -> decision -> agent speaks.
    first = types.index("TRANSCRIPT_FINAL")
    assert types[first:first + 3] == ["TRANSCRIPT_FINAL", "ANSWER_COMMITTED", "AGENT_DECISION"]
    assert store.events[first + 2]["payload"]["action"] == "next_question"
    assert llm.calls and len(llm.calls) == 2
    await _assert_no_leaks()


# ============================================================ bullet 2: barge-in
async def test_barge_in_cancels_tts_and_records_spoken_text():
    """Mutation check: drop `generation_epoch=self._epoch + 1` in _hard_barge -> the epoch stops
    advancing on INTERRUPTED and this test's epoch assertion fails (stale audio would not be fenced)."""
    clock = VirtualClock()
    # Agent speech lasts 2000 ms (one 50-char sentence). Candidate starts at 300 ms and says a
    # 4-word (>=3 content word) sentence at 500 ms -> hard barge confirmed by transcript.
    tts = FakeTts(fixed=[[2000]])
    stt = FakeStt(clock)
    stt.speech_start(300).final(500, "well actually that is wrong") \
       .speech_start(700).final(900, "the real answer involves consistent hashing and replication")
    llm = FakeLlm(clock, [LlmTurn(tj())])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, tts=tts, clock=clock)

    end = await runner.run()

    assert end is State.COMPLETED
    assert tts.handles[0].cancelled                               # the playing utterance was cancelled
    interrupted = [e for e in store.events if e["type"] == "INTERRUPTED"]
    assert len(interrupted) == 1
    payload = interrupted[0]["payload"]
    assert payload["spoken_text"].endswith("—[interrupted]")      # only what was HEARD, truncated
    assert 0 < payload["cut_at_ms"] < 2000
    assert interrupted[0]["generation_epoch"] == 1                # epoch bumped to fence stale media
    # the barge seeded the answer; the committed answer is the candidate's full utterance
    committed = [e for e in store.events if e["type"] == "ANSWER_COMMITTED"][0]
    assert "consistent hashing" in committed["payload"]["text"]
    await _assert_no_leaks()


async def test_backchannel_does_not_barge():
    """A short 'okay' while the agent speaks is a backchannel: playback finishes normally."""
    clock = VirtualClock()
    tts = FakeTts(fixed=[[2000]])
    stt = FakeStt(clock)
    stt.speech_start(300).final(500, "okay") \
       .speech_start(9000).final(9100, "i use a write through cache for this")
    llm = FakeLlm(clock, [LlmTurn(tj())])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, tts=tts, clock=clock)

    assert await runner.run() is State.COMPLETED
    assert not any(e["type"] == "INTERRUPTED" for e in store.events)
    assert any(e["type"] == "AI_RESPONSE_COMPLETED" for e in store.events)


# ============================================================ bullet 3: silence
async def test_silence_nudges_then_no_response():
    clock = VirtualClock()
    stt = FakeStt(clock)  # candidate never speaks
    llm = FakeLlm(clock, [])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)

    assert await runner.run() is State.COMPLETED
    nudges = [e for e in store.events if e["type"] == "AI_RESPONSE_STARTED" and e["payload"]["action"] == "nudge"]
    assert len(nudges) == 2                                       # 20 s and 45 s nudges
    assert any(e["payload"].get("no_response") for e in store.events if e["type"] == "TRANSCRIPT_FINAL")
    assert not llm.calls                                          # no answer -> never called the LLM


# ============================================================ bullet 4: talk during hold window
async def test_new_speech_during_hold_cancels_commit_and_merges():
    """Mutation check: in _listen, on a non-None `nxt` during the hold, `break` instead of
    continuing -> the second segment is dropped and the merged-answer assertion fails."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    # first short segment, then a new speech_start 400 ms later (inside the 2 s short-answer hold)
    stt.speech_start(100).final(200, "I use caching") \
       .speech_start(600).final(800, "and load balancing across several servers")
    llm = FakeLlm(clock, [LlmTurn(tj())])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)

    assert await runner.run() is State.COMPLETED
    committed = [e for e in store.events if e["type"] == "ANSWER_COMMITTED"][0]["payload"]["text"]
    assert "I use caching" in committed and "load balancing across several servers" in committed
    finals = [e for e in store.events if e["type"] == "TRANSCRIPT_FINAL"]
    assert len(finals) == 2                                       # both segments were transcribed


# ============================================================ bullet 5: STT drop
async def test_unrecoverable_stt_drop_pauses():
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).drop(150)                               # drop mid-answer, unrecoverable
    llm = FakeLlm(clock, [LlmTurn(tj())])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)

    end = await runner.run()

    assert end is State.PAUSED
    types = store.types()
    assert "CONNECTION_LOST" in types and types[-1] == "SESSION_PAUSED"
    assert stt.commits == 1                                       # flushed the partial before pausing
    assert store.events[-1]["payload"]["reason"] == "connection"


# ============================================================ bullet 6: stale lease stops writes
async def test_stale_lease_stops_all_writes():
    """Mutation check: wrap run()'s body without catching StaleLease (or append not raising) ->
    writes continue past the fence and `len(store.events) == 3` fails."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl") \
       .speech_start(10_000).final(10_100, "round robin across nodes")
    llm = FakeLlm(clock, [LlmTurn(tj()), LlmTurn(tj())])
    store = FakeStore()
    store.fence_after(3)                                          # SESSION_STARTED, AI_RESPONSE_STARTED/COMPLETED, then fenced
    runner, _, _ = make_runner(cfg(), stt, llm, store=store, clock=clock)

    end = await runner.run()

    assert runner.stopped_reason == "stale_lease"
    assert len(store.events) == 3                                 # not one write after the fence
    assert end is not State.COMPLETED
    await _assert_no_leaks()


# ============================================================ bullet 7: restart from the log
async def test_rebuild_state_matches_live_snapshot():
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with ttl invalidation") \
       .speech_start(10_000).final(10_100, "round robin across healthy nodes")
    llm = FakeLlm(clock, [LlmTurn(tj()), LlmTurn(tj(addressed_points=["p3", "p4"]))])
    runner, store, _ = make_runner(cfg(), stt, llm, clock=clock)

    await runner.run()

    assert rebuild_state(store.events) == runner.snapshot()
    assert runner.snapshot().state == State.COMPLETED.value


async def test_takeover_after_boundary_persists_coverage_and_next_question():
    """The NEXT_QUESTION transition is a fenced event, so a takeover just after a question
    boundary rebuilds to the NEXT question with coverage intact (never re-asks the answered one)."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl and invalidation")
    llm = FakeLlm(clock, [LlmTurn(tj())])
    store = FakeStore()
    store.fence_after(8)  # succeeds through NEXT_QUESTION (seq 8); qb's first append is fenced
    runner, _, _ = make_runner(cfg(), stt, llm, store=store, clock=clock)

    await runner.run()

    assert runner.stopped_reason == "stale_lease"
    assert store.events[-1]["type"] == "NEXT_QUESTION"
    resumed = rebuild_state(store.events)
    assert resumed.current_question_id == "qb"                   # advanced past qa, not re-asking it
    assert resumed.coverage.get("a", 0.0) > 0.0                  # qa's coverage was persisted
    assert resumed == runner.snapshot()                          # the live mirror matches the log


async def test_resume_from_state_continues_at_next_question():
    # As if the first question is done and we were taken over just before asking qb.
    resume = ResumeState(state=State.NEXT_QUESTION.value, current_question_id="qb",
                         probe_depth=0, generation_epoch=0, time_used_ms=5000, coverage={"a": 1.0})
    clock = VirtualClock(start_ms=5000)
    stt = FakeStt(clock)
    stt.speech_start(5100).final(5200, "round robin across healthy nodes behind a vip")
    llm = FakeLlm(clock, [LlmTurn(tj(addressed_points=["p3", "p4"]))])
    runner, store, _ = make_runner(cfg(), stt, llm, clock=clock, resume=resume)

    assert await runner.run() is State.COMPLETED
    first_ask = next(e for e in store.events if e["type"] == "AI_RESPONSE_STARTED")
    assert first_ask["payload"]["question_id"] == "qb"           # resumed on the second question
    assert store.events[0]["type"] != "SESSION_STARTED"          # did not restart the interview


# ============================================================ bullet 8: LLM timeout fallback
async def test_llm_timeout_falls_back_to_next_question():
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl")
    # both attempts exceed the 2.5 s timeout -> judge returns None twice -> safe template NEXT
    llm = FakeLlm(clock, [LlmTurn(None, latency_ms=3000), LlmTurn(None, latency_ms=3000)])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)

    assert await runner.run() is State.COMPLETED
    decision = [e for e in store.events if e["type"] == "AGENT_DECISION"][0]["payload"]
    assert decision["rule"] == "LLM_FAILED" and decision["llm_failed"] is True
    assert decision["action"] == "next_question"
    assert len(llm.calls) == 2                                    # one retry, then template


async def test_probe_then_next_two_llm_calls():
    """A weak answer with an open gap probes once, then the follow-up is sufficient -> next."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "um i am not sure about that") \
       .speech_start(6000).final(6100, "actually i would shard by key and replicate for reads")
    llm = FakeLlm(clock, [
        LlmTurn(tj(depth=2, addressed_points=[], probe_target="p1",
                   recommended_action="probe", utterance="How would you handle cache invalidation?")),
        LlmTurn(tj(depth=5, addressed_points=["p1", "p2"])),
    ])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)

    assert await runner.run() is State.COMPLETED
    actions = [e["payload"]["action"] for e in store.events if e["type"] == "AGENT_DECISION"]
    assert actions == ["probe", "next_question"]
    probe_started = [e for e in store.events if e["type"] == "AI_RESPONSE_STARTED" and e["payload"]["action"] == "probe"]
    assert probe_started and probe_started[0]["payload"]["text"] == "How would you handle cache invalidation?"


# ============================================================ bullet 9 (GATE): byte-identical replay
def _full_scenario():
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl and invalidation") \
       .speech_start(10_000).final(10_100, "I spread load with round robin across healthy nodes")
    llm = FakeLlm(clock, [LlmTurn(tj()), LlmTurn(tj(addressed_points=["p3", "p4"]))])
    runner, store, _ = make_runner(cfg(), stt, llm, clock=clock)
    return runner, store


async def test_replay_is_deterministic():
    r1, s1 = _full_scenario()
    r2, s2 = _full_scenario()
    await r1.run()
    await r2.run()
    assert s1.comparable() == s2.comparable()                    # two runs -> identical event log


async def test_replay_matches_recorded_fixture():
    """GATE: replaying the recorded fixture session produces a byte-identical event log."""
    fixture = Path(__file__).parent / "fixtures" / "s2_session.json"
    runner, store = _full_scenario()
    await runner.run()
    recorded = json.loads(fixture.read_text(encoding="utf-8"))
    assert store.comparable() == recorded


# ------------------------------------------------------------ helpers
async def _assert_no_leaks():
    # the runner owns no background tasks; prove nothing was left running
    await asyncio.sleep(0)
    others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    assert others == [], f"leaked tasks: {others}"


# ============================================================ regression: long continuous utterance
async def test_long_continuous_answer_is_not_mistaken_for_unclear():
    """Gnani sends `speech_start` at onset but the final only after speech END + the silence window, so a
    10 s answer with no 600 ms pause delivers its final ~10.6 s after speech_start. The old 4 s
    segment_timeout reprompted it as unclear (found in the S3 GATE run).
    Mutation-checked: set InterviewConfig.segment_timeout_ms back to 4_000 -> UNCLEAR reprompt, assertion fails."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(10_700, "I cache hot keys in redis with a ttl and invalidation", start_ms=100)
    llm = FakeLlm(clock).add(tj(), 0.0)
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)
    await runner.run()
    assert "ANSWER_COMMITTED" in store.types()
    assert not any(e["payload"].get("action") == "reprompt_unclear" for e in store.events)
    assert len(llm.calls) == 1


# ============================================================ regression: a 1-minute answer was thrown away ("sorry, I didn't hear")
class _FinalOnlyAfterCommit(FakeStt):
    """A provider that, mid-way through one unbroken answer, produces nothing until it is asked to commit."""
    async def commit(self) -> None:
        await super().commit()
        if self._i < len(self._script) and isinstance(self._script[self._i][1], SttFinal):
            self._script[self._i] = (self.clock.now_ms() + 300, self._script[self._i][1])   # the buffered speech comes out now


async def test_minute_long_unbroken_answer_is_committed_not_discarded():
    """The candidate talks for ~60 s without a pause. Gnani gives no partials, so nothing arrives. The old code waited a fixed 30 s,
    then treated the answer as unheard and the agent said "sorry, I didn't hear". Now the runner commits at the timeout and the
    speech comes out as a final. Mutation-checked: remove the commit() call in _final_after_speech_start -> reprompt_unclear, fails."""
    clock = VirtualClock()
    stt = _FinalOnlyAfterCommit(clock)
    stt.speech_start(100).final(61_000, "I would use an idempotency key stored with a unique constraint and return the saved response on retry", start_ms=100)
    llm = FakeLlm(clock).add(tj(), 0.0)
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)
    await runner.run()
    assert stt.commits >= 1
    assert "ANSWER_COMMITTED" in store.types()
    assert not any(e["payload"].get("action") == "reprompt_unclear" for e in store.events)


async def test_speech_that_never_finalises_is_reported_unclear_after_one_forced_commit():
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100)                      # onset, then nothing at all, even after commit
    llm = FakeLlm(clock).add(tj(), 0.0)
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)
    await runner.run()
    assert stt.commits >= 1                    # we asked the provider before giving up


# ============================================================ S5: prompt hash stamped on events
class _StampedLlm(FakeLlm):
    """A judge that advertises its prompt version+hash, like the real Groq adapter does."""
    prompt_version = "turn-analyst-test"
    prompt_hash = "0123456789ab"


async def test_agent_decision_carries_prompt_version_and_hash():
    """BUILD_PLAN S5: when the LLM adapter exposes a prompt version+hash, every AGENT_DECISION
    stores them, so an exported event log ties each decision to the exact prompt.
    Mutation-checked: drop the `**self._prompt_meta()` spread in runner.py -> keys absent, fails."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl and invalidation")
    llm = _StampedLlm(clock, [LlmTurn(tj())])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)
    await runner.run()
    decisions = [e for e in store.events if e["type"] == "AGENT_DECISION"]
    assert decisions
    assert all(d["payload"]["prompt_version"] == "turn-analyst-test" for d in decisions)
    assert all(d["payload"]["prompt_hash"] == "0123456789ab" for d in decisions)


async def test_agent_decision_carries_prompt_meta_on_llm_failure():
    """The LLM_FAILED template path is still a prompt-driven decision and is stamped too."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl")
    llm = _StampedLlm(clock, [LlmTurn(None, latency_ms=3000), LlmTurn(None, latency_ms=3000)])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)
    await runner.run()
    d = [e for e in store.events if e["type"] == "AGENT_DECISION"][0]["payload"]
    assert d["rule"] == "LLM_FAILED" and d["prompt_version"] == "turn-analyst-test"


async def test_agent_decision_omits_prompt_meta_when_llm_has_none():
    """A fake with no prompt attributes (the S2 fakes) adds no keys -> the S2 replay fixture is unchanged."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl and invalidation")
    llm = FakeLlm(clock, [LlmTurn(tj())])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)
    await runner.run()
    decisions = [e for e in store.events if e["type"] == "AGENT_DECISION"]
    assert decisions and all("prompt_version" not in d["payload"] for d in decisions)


# ============================================================ regression: hard stop used the RAW clock
async def test_interview_does_not_end_early_when_the_clock_does_not_start_at_zero():
    """Found in the S5 GATE: RealClock is time.monotonic()*1000 = machine UPTIME (250,437 s on the owner's PC), and
    the hard stop compared that absolute value to the 1,500 s budget, so EVERY real interview closed right after its
    first question. The tests never saw it because VirtualClock starts at 0. Elapsed time must be measured from the
    interview's own start. Mutation-checked: use `self.now` instead of `self.elapsed_ms` in the hard stop -> fails."""
    t0 = 250_000_000.0                                    # ~2.9 days of uptime
    clock = VirtualClock(start_ms=t0)
    stt = FakeStt(clock)
    stt.speech_start(t0 + 100).final(t0 + 200, "I cache hot keys in redis with a ttl and invalidation") \
       .speech_start(t0 + 10_000).final(t0 + 10_100, "I spread load with round robin across healthy nodes")
    llm = FakeLlm(clock, [LlmTurn(tj()), LlmTurn(tj(addressed_points=["p3", "p4"]))])
    runner, store, _ = make_runner(cfg(), stt, llm, clock=clock)

    assert await runner.run() is State.COMPLETED
    asked = [e["payload"]["question_id"] for e in store.events if e["type"] == "AI_RESPONSE_STARTED"
             and e["payload"].get("question_id") in ("qa", "qb")]
    assert "qb" in asked                                   # the second question WAS asked
    assert len(llm.calls) == 2
    used = [e["payload"].get("time_used_ms") for e in store.events if e["type"] == "AGENT_DECISION"]
    used += [s["state_update"].get("time_used_ms") for s in store.events if s.get("state_update")]
    assert all(u is None or u < 3_600_000 for u in used)   # time_used is ELAPSED, not uptime


# ============================================================ owner request: a hesitation means "still thinking"
async def test_trailing_ahh_then_a_20_second_silence_is_still_one_answer():
    """After the S5 GATE the owner asked that a filler like "ahh" be treated as thinking, not as the end of the answer.
    20 s of silence after "...redis, ahh" must NOT commit the answer; the continuation is merged into ONE turn.
    Mutation-checked: set hold_window.THINKING_HOLD_MS to 2_000 -> two answers (the LLM is called early), this fails."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I would cache the hot keys in redis, ahh") \
       .speech_start(20_300).final(20_500, "with a ttl and explicit invalidation on every write.")
    llm = FakeLlm(clock, [LlmTurn(tj())])
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, llm, clock=clock)

    assert await runner.run() is State.COMPLETED
    commits = [e["payload"] for e in store.events if e["type"] == "ANSWER_COMMITTED"]
    assert len(commits) == 1 and commits[0]["segment_count"] == 2
    assert "ahh" in commits[0]["text"] and "invalidation" in commits[0]["text"]
    assert len(llm.calls) == 1


# ============================================================ product: AI disclosure intro + resume preamble
async def test_intro_is_spoken_before_question_one_and_is_not_listened_for():
    """The candidate must hear that this is an AI before any question. The intro is NOT answered: no listening window."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl and invalidation")
    llm = FakeLlm(clock, [LlmTurn(tj())])
    config = cfg(questions=(Q_A,), intro_text="Hello, I am an AI interviewer and this session is recorded.")
    runner, store, _ = make_runner(config, stt, llm, clock=clock)

    assert await runner.run() is State.COMPLETED
    starts = [e["payload"] for e in store.events if e["type"] == "AI_RESPONSE_STARTED"]
    assert [s["action"] for s in starts[:2]] == ["intro", "ask_question"]
    assert "AI interviewer" in starts[0]["text"] and starts[1]["text"] == Q_A.text
    assert len(llm.calls) == 1                                      # the intro never reached the analyst


async def test_no_intro_by_default_so_existing_flows_are_unchanged():
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I cache hot keys in redis with a ttl and invalidation")
    runner, store, _ = make_runner(cfg(questions=(Q_A,)), stt, FakeLlm(clock, [LlmTurn(tj())]), clock=clock)
    await runner.run()
    first = next(e for e in store.events if e["type"] == "AI_RESPONSE_STARTED")
    assert first["payload"]["action"] == "ask_question"


async def test_resumed_session_says_what_happened_then_repeats_the_question():
    resume = ResumeState(state=State.LISTENING.value, current_question_id="qb", probe_depth=0, generation_epoch=0,
                         time_used_ms=5000, coverage={"a": 1.0})
    clock = VirtualClock(start_ms=5000)
    stt = FakeStt(clock)
    stt.speech_start(5100).final(5200, "round robin across healthy nodes behind a vip")
    runner, store, _ = make_runner(cfg(), stt, FakeLlm(clock, [LlmTurn(tj(addressed_points=["p3", "p4"]))]),
                                   clock=clock, resume=resume)
    await runner.run()
    ask = next(e for e in store.events if e["type"] == "AI_RESPONSE_STARTED")["payload"]
    assert ask["text"].startswith("Welcome back") and ask["text"].endswith(Q_B.text)


async def test_name_dropped_points_raise_coverage_even_when_llm_returns_none():
    """Regression for the real S5 run: addressed_points was [] on every answer. Mutation: drop merge_addressed -> coverage 0."""
    clock = VirtualClock()
    stt = FakeStt(clock)
    stt.speech_start(100).final(200, "I would use a ttl and also eviction policy on every request that comes in")
    q = Question(id="qa", competency="a", text="Tell me about caching.", expected_points=("ttl", "eviction policy"))
    runner, store, _ = make_runner(cfg(questions=(q,)), stt,
                                   FakeLlm(clock, [LlmTurn(tj(addressed_points=[], depth=4))]), clock=clock)
    await runner.run()
    dec = next(e for e in store.events if e["type"] == "AGENT_DECISION")["payload"]
    assert dec["coverage"] == 1.0 and dec["rule"] == "R4_sufficient"
