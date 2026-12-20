"""Ports: the seams between the pure interview brain (runner.py) and the outside world.

The runner (BUILD_PLAN S2) is deterministic and does no real I/O or sleeping. Everything
that touches a socket, an LLM or Postgres is behind one of these Protocols, so the whole
state machine is driven in tests by in-memory fakes on a VIRTUAL clock (tests/fakes.py):
a scripted 5-minute interview runs in milliseconds and is byte-for-byte reproducible.

Time model (docs/ENGINEERING_RULES.md rule 4): the runner never calls time.monotonic()/sleep(). It asks
`SttPort.next_within(deadline_ms)` for the next audio event *or* a timeout, and reads the
clock only through `Clock.now_ms()`. Fakes advance a virtual clock as they answer, so the
hold window, silence nudges and barge-in all resolve without wall-clock time.

Concrete adapters that wrap the S1 voice classes (SttSession, TtsPool) and the Postgres
event store are wired by the S3 gateway; S2 ships only the Protocols and the fakes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class SttUnavailable(Exception):
    """The STT stream dropped and could not be recovered (SttSession exhausted its reconnects).
    The runner pauses the interview (Scenario D) rather than losing the committed answer."""


# ---- audio input events (engine-local; the S3 adapter maps voice.stt_session -> these) ----


@dataclass(frozen=True)
class SttSpeechStart:
    """Gnani `speech_start`: the candidate began a segment. `at_ms` is our audio clock."""

    at_ms: float


@dataclass(frozen=True)
class SttFinal:
    """Gnani final transcript for one VAD segment (finals only, no partials: PROVIDER_FACTS)."""

    text: str
    start_ms: float
    end_ms: float
    cut_reason: str | None = None


SttEvent = SttSpeechStart | SttFinal


# ---- ports ----------------------------------------------------------------------------


class Clock(Protocol):
    def now_ms(self) -> float:
        """Monotonic position on the interview's virtual timeline, in milliseconds."""
        ...


@runtime_checkable
class SttPort(Protocol):
    async def next_within(self, deadline_ms: float) -> SttEvent | None:
        """The next STT event if it arrives at or before `deadline_ms` (clock time), else
        None once the clock reaches `deadline_ms`. Raises on an unrecoverable drop."""
        ...

    async def commit(self) -> None:
        """Flush any buffered audio to a final (used on pause/disconnect)."""
        ...


class SpeechHandle(Protocol):
    durations_ms: list[int]
    total_ms: int

    def cancel(self) -> None:
        """Barge-in: stop playback now (the real pool closes + promotes the warm spare)."""
        ...


class TtsPort(Protocol):
    async def speak(self, sentences: list[str]) -> SpeechHandle:
        ...


@dataclass(frozen=True)
class TurnRequest:
    """What the live Turn Analyst LLM is given (blueprint 9.6). The answer is DATA."""

    question_text: str
    expected_points: tuple[str, ...]
    answer_text: str
    allowed_actions: tuple[str, ...]
    probe_depth: int
    history: tuple[str, ...] = ()  # spoken_text of prior agent turns only


class LlmTurnPort(Protocol):
    async def judge(self, req: TurnRequest, *, timeout_ms: float):
        """Return a TurnJudgment, or None on timeout/failure (the port owns the timeout so
        virtual-time handling stays in the fake). The runner retries once, then templates."""
        ...


class Store(Protocol):
    async def append(
        self,
        *,
        type: str,
        payload: dict[str, Any],
        generation_epoch: int,
        state_update: dict[str, Any] | None = None,
    ) -> int:
        """Append one fenced event (+ optional session-state columns) in one transaction.
        Raises StaleLease (app.persistence.event_store) if our lease epoch was taken over."""
        ...

    async def events_after(self, after_seq: int) -> list[dict[str, Any]]:
        ...


# ---- interview configuration ----------------------------------------------------------


@dataclass(frozen=True)
class Question:
    id: str
    competency: str
    text: str
    expected_points: tuple[str, ...]
    tier: int = 2


@dataclass(frozen=True)
class InterviewConfig:
    duration_s: float
    weights: dict[str, float]              # competency -> weight, sums to 1.0
    questions: tuple[Question, ...]        # one anchor per competency, in ask order (S2)
    intro_text: str = ""                   # spoken before question 1 (AI disclosure); "" = no intro (tests, offline replay)
    closing_text: str = "Thank you. That's the end of the interview; the hiring team will be in touch."
    max_probe_depth: int = 2
    # silence schedule (Scenario C), milliseconds from entering LISTENING with no segments:
    nudge_1_ms: int = 20_000
    nudge_2_ms: int = 45_000
    no_answer_ms: int = 75_000
    # speech_start with no following final => unclear. Gnani emits NO partials and no speech_end: the final
    # arrives after speech END + the silence window, so this must exceed the longest continuous utterance
    # we accept, not a pause length. (4 s reprompted any answer spoken for more than ~3.4 s.)
    segment_timeout_ms: int = 20_000
    # When that timeout passes with the candidate still mid-answer we do NOT discard the speech: we ask the provider to
    # `commit` (force a final) and wait this long for it. Only if nothing comes back is the answer treated as unheard.
    # (Before this, a ~1 minute answer with no pause hit the old 30 s timeout and the agent said "sorry, I didn't hear".)
    commit_wait_ms: int = 6_000
    llm_timeout_ms: float = 2_500.0
    barge_confirm_ms: int = 600            # hard barge-in confirm window (blueprint 8.4 B)
    hard_barge_words: int = 3

    def question_for(self, qid: str) -> Question | None:
        return next((q for q in self.questions if q.id == qid), None)


@dataclass(frozen=True)
class ResumeState:
    """The session row a new owner reads to resume (Scenario F). In S2 it is reconstructed
    from the event log by folding the state_update each event carried (runner.rebuild_state)."""

    state: str
    current_question_id: str | None = None
    probe_depth: int = 0
    generation_epoch: int = 0
    time_used_ms: int = 0
    coverage: dict[str, float] = field(default_factory=dict)
