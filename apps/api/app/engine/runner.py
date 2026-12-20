"""InterviewRunner: the interview brain (BUILD_PLAN S2), the blueprint state machine (§10).

One async coroutine drives a whole interview against four ports (ports.py). It owns NO
background tasks, so there is nothing to leak. It never sleeps or reads a wall clock: all
timing is `Clock.now_ms()` plus `SttPort.next_within(deadline)`, which returns the next
audio event or a timeout. On a virtual clock a 5-minute interview replays in milliseconds
and is byte-for-byte reproducible (the S2 gate).

The split the blueprint insists on (9.4): the LLM only *proposes* a `TurnJudgment`; CODE
decides every transition via the pure `decide()`. Guardrails (`check_utterance`) sit between
the chosen action and TTS. Barge-in cancels TTS, bumps `generation_epoch`, and records what
the candidate actually HEARD (`spoken_text`) so the agent never assumes otherwise.

Durability: every transition is a fenced event (`Store.append`, carrying `generation_epoch`),
and the session-state columns move in the SAME append. A takeover reads the folded state
(`rebuild_state`) and resumes; a stale lease makes the next append raise and stops all writes.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.agent.guardrails import TEMPLATES, check_utterance
from app.engine.coverage import merge_addressed
from app.engine.decide import allowed_actions, decide
from app.engine.hold_window import FILLER_END, hold_window_ms
from app.engine.models import Action, QuestionCtx, TurnJudgment
from app.engine.planner import allocate, should_complete
from app.engine.ports import (
    Clock,
    InterviewConfig,
    LlmTurnPort,
    Question,
    ResumeState,
    Store,
    SttEvent,
    SttFinal,
    SttPort,
    SttSpeechStart,
    SttUnavailable,
    TtsPort,
    TurnRequest,
)
from app.engine.spoken_text import spoken_text
from app.persistence.event_store import StaleLease
from app.voice.sentence_splitter import split_sentences

# words that do NOT confirm a hard barge-in on their own (blueprint 8.4 B: backchannels)
_BACKCHANNEL = {"okay", "ok", "mmhmm", "mmm", "mm", "right", "yeah", "yes", "uhhuh", "sure"}
_IGNORE_WORD = FILLER_END | _BACKCHANNEL


class State(StrEnum):
    ASKING_QUESTION = "ASKING_QUESTION"
    LISTENING = "LISTENING"
    PROCESSING_ANSWER = "PROCESSING_ANSWER"
    REPROMPTING = "REPROMPTING"
    PROBING = "PROBING"
    NEXT_QUESTION = "NEXT_QUESTION"
    COMPLETING = "COMPLETING"
    COMPLETED = "COMPLETED"
    PAUSED = "PAUSED"


_TERMINAL = {State.COMPLETED, State.PAUSED}
RESUME_PREFIX = "Welcome back, we were disconnected for a moment. Let me ask that again. "


@dataclass(frozen=True)
class _Barge:
    first_final: SttFinal | None  # the segment that confirmed the barge, if any


@dataclass
class _Answer:
    text: str = ""
    segments: int = 0
    no_response: bool = False
    unclear: bool = False


@dataclass
class _Speech:
    """What to speak when next entering an agent-speech state (set by the previous turn)."""

    action: str
    text: str
    state: State


def _content_words(text: str) -> list[str]:
    return [w for w in text.lower().split() if w.strip(".,!?;:") not in _IGNORE_WORD]


def _intelligible(text: str) -> bool:
    return len(text.split()) >= 2 and bool(text.strip())


class InterviewRunner:
    def __init__(
        self,
        config: InterviewConfig,
        *,
        stt: SttPort,
        tts: TtsPort,
        llm: LlmTurnPort,
        store: Store,
        clock: Clock,
        resume: ResumeState | None = None,
    ):
        if not config.questions:
            raise ValueError("config has no questions")
        self.config = config
        self.stt, self.tts, self.llm, self.store, self.clock = stt, tts, llm, store, clock
        self._alloc = allocate(config.duration_s, config.weights).allocations

        # mutable state (mirrors the session-row columns we persist via state_update)
        self.state: State = State.ASKING_QUESTION
        self._epoch = 0
        self._time_used_ms = 0
        self._origin_ms: float | None = None   # clock value at interview start (set on first use, after any resume)
        self._coverage: dict[str, float] = {}
        self._q_index = 0
        self._current_qid: str | None = None
        self._probe_depth = 0

        # per-question working set (not all persisted; rebuilt on resume at a question boundary)
        self._covered: frozenset[str] = frozenset()
        self._clarify_used = 0
        self._reprompt_count = 0
        self._redirected = False
        self._last_coverage = 0.0
        self._cur_competency: str | None = None
        self._competency_started_ms = 0.0

        self._history: list[str] = []
        self._uid = 0
        self._pending: _Speech | None = None
        self.last_seq = 0
        self.stopped_reason: str | None = None  # "stale_lease" / "connection" when it stopped early

        if resume is not None:
            self._restore(resume)

    # ---- public ------------------------------------------------------------------------
    @property
    def now(self) -> float:
        return self.clock.now_ms()

    @property
    def elapsed_ms(self) -> float:
        """Interview time used so far. The clock's absolute value is NOT the interview's age: RealClock is
        time.monotonic() (machine uptime), so the hard stop must use time since THIS interview started, carrying
        over the persisted time_used_ms on a resume (which also leaves paused time out of the budget)."""
        if self._origin_ms is None:
            self._origin_ms = self.clock.now_ms() - self._time_used_ms
        return self.clock.now_ms() - self._origin_ms

    def snapshot(self) -> ResumeState:
        return ResumeState(
            state=self.state.value,
            current_question_id=self._current_qid,
            probe_depth=self._probe_depth,
            generation_epoch=self._epoch,
            time_used_ms=self._time_used_ms,
            coverage=dict(self._coverage),
        )

    async def run(self) -> State:
        self._origin_ms = self.clock.now_ms() - self._time_used_ms   # the interview's own t=0 (resume: minus time already used)
        try:
            if self._pending is None:  # fresh start (not resumed mid-flight)
                await self._start()
            while self.state not in _TERMINAL:
                await self._turn()
        except StaleLease:
            # The fenced append already rolled back; we are a zombie. Write nothing more.
            self.stopped_reason = "stale_lease"
        except SttUnavailable:
            try:
                await self._pause("connection")
            except StaleLease:  # a disconnect racing a takeover: still stop cleanly
                self.stopped_reason = "stale_lease"
        return self.state

    # ---- lifecycle ---------------------------------------------------------------------
    async def _start(self) -> None:
        self._enter_question(0)
        q = self.config.questions[0]
        if self.config.intro_text:
            # Spoken AI disclosure + ground rules BEFORE question 1 (product requirement: the candidate must know it is an AI).
            self._pending = _Speech("intro", self.config.intro_text, State.ASKING_QUESTION)
        await self._emit(
            "SESSION_STARTED",
            {"duration_ms": int(self.config.duration_s * 1000), "question_count": len(self.config.questions)},
            state=State.ASKING_QUESTION,
            current_question_id=q.id,
            probe_depth=0,
            time_used_ms=0,
            generation_epoch=0,
            coverage={},
        )

    def _enter_question(self, i: int) -> None:
        q = self.config.questions[i]
        self._q_index = i
        self._current_qid = q.id
        self._probe_depth = 0
        self._covered = frozenset()
        self._clarify_used = 0
        self._reprompt_count = 0
        self._redirected = False
        self._last_coverage = 0.0
        self.state = State.ASKING_QUESTION
        if q.competency != self._cur_competency:
            self._cur_competency = q.competency
            self._competency_started_ms = self.now
        self._pending = _Speech("ask_question", q.text, State.ASKING_QUESTION)

    async def _turn(self) -> None:
        q = self.config.questions[self._q_index]
        speech = self._pending
        assert speech is not None
        barge = await self._ask(speech, q)
        if speech.action == "intro":
            # The intro is not a question: nothing is listened for. Whatever the candidate said over it is dropped
            # (a cut-off intro still counts as delivered: the consent screen already told them everything in writing).
            self._pending = _Speech("ask_question", q.text, State.ASKING_QUESTION)
            return
        result = await self._listen(q, barge.first_final if barge else None)
        if result.no_response:
            await self._advance()
            return
        if result.unclear:
            if self._reprompt_count < 2:
                self._reprompt_count += 1
                clip = "reprompt_unclear" if self._reprompt_count == 1 else "reprompt_unclear_2"
                self._pending = _Speech("reprompt_unclear", TEMPLATES[clip], State.REPROMPTING)
            else:
                await self._advance()  # two failed reprompts: move on (Scenario C)
            return
        await self._process(q, result)

    # ---- agent speech + barge-in (Scenario B) ------------------------------------------
    async def _ask(self, speech: _Speech, q: Question) -> _Barge | None:
        uid = self._next_uid()
        sentences = split_sentences(speech.text) or [speech.text]
        handle = await self.tts.speak(sentences)
        start = self.now
        await self._emit(
            "AI_RESPONSE_STARTED",
            {"utterance_id": uid, "action": speech.action, "text": speech.text,
             "sentence_count": len(sentences), "question_id": q.id},
            state=speech.state,
            current_question_id=q.id,
            probe_depth=self._probe_depth,
        )
        play_deadline = start + handle.total_ms
        pending_speech_at: float | None = None
        while True:
            deadline = play_deadline
            if pending_speech_at is not None:
                deadline = min(play_deadline, pending_speech_at + self.config.barge_confirm_ms)
            ev = await self.stt.next_within(deadline)
            now = self.now
            if ev is None:
                if (
                    pending_speech_at is not None
                    and now < play_deadline
                    and now + 1e-6 >= pending_speech_at + self.config.barge_confirm_ms
                ):
                    # 600 ms of speech, still no transcript: hard barge (blueprint 8.4 B(a))
                    return await self._hard_barge(uid, sentences, handle, start, now, None)
                break  # played to the end with no (confirmed) interruption
            if isinstance(ev, SttSpeechStart):
                await self._emit("SPEECH_STARTED", {"at_ms": ev.at_ms})
                pending_speech_at = ev.at_ms
                continue
            # a final arrived mid-playback
            if len(_content_words(ev.text)) >= self.config.hard_barge_words:
                return await self._hard_barge(uid, sentences, handle, start, now, ev)  # 8.4 B(b)
            pending_speech_at = None  # backchannel: resume playback, ignore it
        await self._emit(
            "AI_RESPONSE_COMPLETED",
            {"utterance_id": uid, "played_ms": handle.total_ms, "spoken_text": speech.text},
        )
        self._history.append(speech.text)
        return None

    async def _hard_barge(self, uid, sentences, handle, start, now, first_final) -> _Barge:
        handle.cancel()
        played_ms = int(now - start)
        spoken = spoken_text(sentences, handle.durations_ms, played_ms)
        await self._emit(
            "INTERRUPTED",
            {"utterance_id": uid, "cut_at_ms": played_ms, "spoken_text": spoken},
            generation_epoch=self._epoch + 1,  # fence stale LLM/TTS/audio for this utterance
        )
        self._history.append(spoken)
        return _Barge(first_final=first_final)

    # ---- listening: hold window + silence (Scenarios A, C) -----------------------------
    async def _listen(self, q: Question, seed: SttFinal | None) -> _Answer:
        self.state = State.LISTENING
        texts: list[str] = []
        ev: SttEvent | None = seed
        if ev is None:
            ev = await self._await_first_speech(q)
            if ev is None:
                return _Answer(no_response=True)
        seg = 0
        while True:
            if isinstance(ev, SttSpeechStart):
                await self._emit("SPEECH_STARTED", {"at_ms": ev.at_ms})
                nxt = await self._final_after_speech_start()
                if nxt is None:
                    break  # speech_start, and even a forced commit produced no final => unintelligible
                ev = nxt
                continue
            texts.append(ev.text)
            await self._emit(
                "TRANSCRIPT_FINAL",
                {
                    "segment_id": f"{q.id}-s{seg}",
                    "text": ev.text,
                    "start_ms": ev.start_ms,
                    "end_ms": ev.end_ms,
                    "question_id": q.id,
                    "answer_committed": False,
                },
                state=State.LISTENING,
            )
            seg += 1
            hold = hold_window_ms(" ".join(texts)).ms
            nxt = await self.stt.next_within(self.now + hold)
            if nxt is None:
                break  # hold expired with no new speech => the answer is finished
            ev = nxt  # candidate spoke again during the hold: cancel the commit, keep listening
        merged = " ".join(texts).strip()
        if not _intelligible(merged):
            return _Answer(unclear=True)
        await self._emit(
            "ANSWER_COMMITTED",
            {"question_id": q.id, "text": merged, "segment_count": seg, "answer_committed": True},
            state=State.LISTENING,
            time_used_ms=int(self.elapsed_ms),
        )
        return _Answer(text=merged, segments=seg)

    async def _final_after_speech_start(self) -> SttEvent | None:
        """The candidate started speaking. Gnani emits no partials, only a final after a pause, so a long unbroken answer produces
        nothing for a while. After `segment_timeout_ms` force a final with commit() and wait `commit_wait_ms` for it, rather than
        throwing the speech away."""
        nxt = await self.stt.next_within(self.now + self.config.segment_timeout_ms)
        if nxt is not None:
            return nxt
        await self.stt.commit()
        return await self.stt.next_within(self.now + self.config.commit_wait_ms)

    async def _await_first_speech(self, q: Question) -> SttEvent | None:
        start = self.now
        schedule = [
            (self.config.nudge_1_ms, "nudge_20s"),
            (self.config.nudge_2_ms, "nudge_45s"),
            (self.config.no_answer_ms, None),
        ]
        for deadline_ms, clip in schedule:
            ev = await self.stt.next_within(start + deadline_ms)
            if ev is not None:
                return ev
            if clip is None:
                await self._emit(
                    "TRANSCRIPT_FINAL",
                    {"question_id": q.id, "text": "", "no_response": True, "answer_committed": True},
                    state=State.LISTENING,
                )
                return None
            barge = await self._ask(_Speech("nudge", TEMPLATES[clip], State.REPROMPTING), q)
            self.state = State.LISTENING
            if barge is not None and barge.first_final is not None:
                return barge.first_final
            if barge is not None:
                nxt = await self._final_after_speech_start()
                if nxt is not None:
                    return nxt
        return None

    # ---- processing: LLM proposes, decide() disposes (Scenario A, blueprint 9.5) -------
    async def _process(self, q: Question, answer: _Answer) -> None:
        ctx = QuestionCtx(
            expected_points=q.expected_points,
            covered_points=self._covered,
            probe_depth=self._probe_depth,
            max_probe_depth=self.config.max_probe_depth,
            competency_remaining_s=self._competency_remaining_s(q),
            clarify_used=self._clarify_used,
            reprompt_count=self._reprompt_count,
            redirected=self._redirected,
        )
        allowed = tuple(sorted(a.value for a in allowed_actions(ctx)))
        req = TurnRequest(q.text, q.expected_points, answer.text, allowed, self._probe_depth, tuple(self._history))

        judgment: TurnJudgment | None = None
        for _ in range(2):  # one repair/fallback retry (blueprint 9.11); then template
            judgment = await self.llm.judge(req, timeout_ms=self.config.llm_timeout_ms)
            if judgment is not None:
                break
        if judgment is None:  # LLM_FAILED ×2 -> template transition to the next question (§10)
            await self._emit(
                "AGENT_DECISION",
                {"action": Action.NEXT.value, "rule": "LLM_FAILED", "llm_failed": True,
                 "coverage": self._last_coverage, "used_llm_utterance": False,
                 **self._prompt_meta()},
                state=State.PROCESSING_ANSWER,
                time_used_ms=int(self.elapsed_ms),
            )
            await self._advance()
            return

        merged = merge_addressed(judgment.addressed_points, answer.text, q.expected_points)
        if len(merged) != len(judgment.addressed_points):      # the logged judgment is the one decide() really saw (audit/replay)
            judgment = judgment.model_copy(update={"addressed_points": merged})
        decision = decide(ctx, judgment)
        self._covered = decision.covered_points
        self._last_coverage = decision.coverage
        utterance, used_llm = self._resolve_utterance(decision.action, decision.use_llm_utterance, judgment, q, answer.text)
        await self._emit(
            "AGENT_DECISION",
            {
                "action": decision.action.value,
                "rule": decision.rule,
                "coverage": decision.coverage,
                "overridden": decision.overridden,
                "used_llm_utterance": used_llm,
                "notes": list(decision.notes),
                "judgment": judgment.model_dump(),
                **self._prompt_meta(),
            },
            state=State.PROCESSING_ANSWER,
            probe_depth=self._probe_depth,
            time_used_ms=int(self.elapsed_ms),
        )
        await self._apply(decision.action, utterance, q)

    def _resolve_utterance(self, action, use_llm, judgment, q, answer_text) -> tuple[str | None, bool]:
        if action == Action.NEXT:
            return None, False
        if action == Action.REPEAT:
            return q.text, False  # cached question audio, no LLM text (blueprint 9.5 rule 1)
        key = {
            Action.PROBE: "probe",
            Action.CLARIFY: "clarify_question",
            Action.REDIRECT: "redirect",
            Action.REPROMPT: "reprompt_unclear",
        }[action]
        if use_llm:
            chk = check_utterance(judgment.utterance, key, q.expected_points, answer_text)
            if chk.ok:
                return judgment.utterance, True
        return TEMPLATES[key], False  # guardrail rejected or no LLM utterance: safe template

    async def _apply(self, action: Action, utterance: str | None, q: Question) -> None:
        if action == Action.PROBE:
            self._probe_depth += 1
            self._pending = _Speech("probe", utterance or TEMPLATES["probe"], State.PROBING)
        elif action == Action.CLARIFY:
            self._clarify_used += 1
            self._pending = _Speech("clarify_question", utterance or TEMPLATES["clarify_question"], State.REPROMPTING)
        elif action == Action.REDIRECT:
            self._redirected = True
            self._pending = _Speech("redirect", utterance or TEMPLATES["redirect"], State.REPROMPTING)
        elif action == Action.REPEAT:
            self._pending = _Speech("repeat", utterance or q.text, State.REPROMPTING)
        elif action == Action.REPROMPT:
            self._reprompt_count += 1
            self._pending = _Speech("reprompt_unclear", utterance or TEMPLATES["reprompt_unclear"], State.REPROMPTING)
        else:  # NEXT
            await self._advance()

    # ---- planning / completion ---------------------------------------------------------
    async def _advance(self) -> None:
        q = self.config.questions[self._q_index]
        new_cov = dict(self._coverage)
        new_cov[q.competency] = max(new_cov.get(q.competency, 0.0), self._last_coverage)
        nxt = self._q_index + 1
        if nxt >= len(self.config.questions) or should_complete(self.elapsed_ms / 1000, self.config.duration_s):
            await self._complete(new_cov)
            return
        q2 = self.config.questions[nxt]
        # Persist the NEXT_QUESTION transition (new coverage + the next question) BEFORE speaking,
        # so a takeover resumes on the right question with coverage intact (rebuild() == snapshot()).
        await self._emit(
            "NEXT_QUESTION",
            {"question_id": q2.id, "from_question_id": q.id},
            state=State.ASKING_QUESTION,
            current_question_id=q2.id,
            probe_depth=0,
            coverage=new_cov,
        )
        self._enter_question(nxt)

    async def _complete(self, coverage: dict[str, float]) -> None:
        await self._ask_fixed(self.config.closing_text, "closing", State.COMPLETING)
        await self._emit(
            "SESSION_COMPLETED",
            {"reason": "plan_complete", "completed_at_ms": int(self.now)},
            state=State.COMPLETED,
            current_question_id=None,
            time_used_ms=int(self.elapsed_ms),
            coverage=coverage,
        )

    async def _ask_fixed(self, text: str, action: str, state: State) -> None:
        """Speak a closing/fixed clip to the end (not interruptible)."""
        uid = self._next_uid()
        sentences = split_sentences(text) or [text]
        handle = await self.tts.speak(sentences)
        start = self.now
        await self._emit(
            "AI_RESPONSE_STARTED",
            {"utterance_id": uid, "action": action, "text": text, "sentence_count": len(sentences)},
            state=state,
        )
        await self.stt.next_within(start + handle.total_ms)  # let the virtual clock pass the audio
        await self._emit(
            "AI_RESPONSE_COMPLETED",
            {"utterance_id": uid, "played_ms": handle.total_ms, "spoken_text": text},
        )

    async def _pause(self, reason: str) -> None:
        try:
            # Ask Gnani to flush (Scenario D). S2 resumes at a question boundary, so any
            # in-progress segment is re-asked on resume, not stitched in here.
            await self.stt.commit()
        except Exception:
            pass
        await self._emit("CONNECTION_LOST", {"last_frame_at": int(self.now)}, generation_epoch=self._epoch + 1)
        await self._emit(
            "SESSION_PAUSED",
            {"reason": reason, "clock_paused_at": int(self.now), "resume_state": self.state.value},
            state=State.PAUSED,
        )

    def _competency_remaining_s(self, q: Question) -> float:
        budget = self._alloc.get(q.competency, 0.0)
        used = (self.now - self._competency_started_ms) / 1000.0
        return max(0.0, budget - used)

    # ---- plumbing ----------------------------------------------------------------------
    def _next_uid(self) -> str:
        self._uid += 1
        return f"u{self._uid}"

    def _prompt_meta(self) -> dict[str, str]:
        """Stamp the live prompt's version + hash onto AGENT_DECISION events (BUILD_PLAN S5), so a
        replayed interview is tied to the exact prompt that produced it. Fakes without these
        attributes contribute nothing (getattr default None)."""
        version = getattr(self.llm, "prompt_version", None)
        if version is None:
            return {}
        return {"prompt_version": version, "prompt_hash": getattr(self.llm, "prompt_hash", "")}

    async def _emit(self, type: str, payload: dict[str, Any], **changes: Any) -> int:
        state_update: dict[str, Any] = {}
        for key, val in changes.items():
            if key == "state":
                self.state = val
                state_update["state"] = val.value
            elif key == "generation_epoch":
                self._epoch = val
                state_update["generation_epoch"] = val
            elif key == "current_question_id":
                self._current_qid = val
                state_update["current_question_id"] = val
            elif key == "probe_depth":
                self._probe_depth = val
                state_update["probe_depth"] = val
            elif key == "time_used_ms":
                self._time_used_ms = val
                state_update["time_used_ms"] = val
            elif key == "coverage":
                self._coverage = dict(val)
                state_update["coverage"] = dict(val)
            else:  # pragma: no cover - guards against a typo'd column name
                raise ValueError(f"unknown state field {key}")
        seq = await self.store.append(
            type=type, payload=payload, generation_epoch=self._epoch, state_update=state_update or None
        )
        self.last_seq = seq
        return seq

    def _restore(self, r: ResumeState) -> None:
        self.state = State(r.state)
        self._current_qid = r.current_question_id
        self._probe_depth = r.probe_depth
        self._epoch = r.generation_epoch
        self._time_used_ms = r.time_used_ms
        self._coverage = dict(r.coverage)
        # Resume is supported at a question boundary: re-ask the current (or first unasked) question.
        idx = 0
        if r.current_question_id is not None:
            idx = next((i for i, q in enumerate(self.config.questions) if q.id == r.current_question_id), 0)
        self._enter_question(idx)
        # Tell a returning candidate what happened instead of silently restarting the question (Scenario D/F).
        self._pending = _Speech("ask_question", RESUME_PREFIX + self.config.questions[idx].text, State.ASKING_QUESTION)


def rebuild_state(events: list[dict[str, Any]]) -> ResumeState:
    """Fold the state_update each event carried into the session row a new owner would read
    (Scenario F). `events` are as `Store.events_after` returns them, each optionally carrying
    `state_update`. Order matters; last writer wins."""
    cur: dict[str, Any] = {"state": State.ASKING_QUESTION.value}
    for e in events:
        su = e.get("state_update") or {}
        for k, v in su.items():
            cur[k] = v
    return ResumeState(
        state=cur.get("state", State.ASKING_QUESTION.value),
        current_question_id=cur.get("current_question_id"),
        probe_depth=int(cur.get("probe_depth", 0)),
        generation_epoch=int(cur.get("generation_epoch", 0)),
        time_used_ms=int(cur.get("time_used_ms", 0)),
        coverage=dict(cur.get("coverage", {})),
    )
