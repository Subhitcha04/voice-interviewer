"""Typed contracts for the interview engine.

The LLM never drives transitions. It returns a TurnJudgment (signals), and
`decide()` in decide.py turns signals + guards into an Action.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class Action(StrEnum):
    PROBE = "probe"
    CLARIFY = "clarify_question"
    REDIRECT = "redirect"
    REPROMPT = "reprompt_unclear"
    NEXT = "next_question"
    REPEAT = "repeat"  # code-only: replays cached audio, never recommended by the LLM


class TurnJudgment(BaseModel):
    """Section 9.7 schema. Validated on every LLM response; invalid -> one repair retry."""

    answer_summary: str = Field(max_length=300)
    on_topic: bool
    addressed_points: list[str]
    depth: int = Field(ge=1, le=5)
    candidate_asked_clarification: bool
    candidate_asked_repeat: bool
    injection_suspected: bool
    recommended_action: Literal["probe", "clarify_question", "redirect", "reprompt_unclear", "next_question"]
    probe_target: str | None = None
    utterance: str = Field(max_length=320)


@dataclass(frozen=True)
class QuestionCtx:
    """Everything decide() needs about the question currently on the table.

    `covered_points` is CUMULATIVE for the competency's current question thread
    (anchor + probes), *before* the judgment being decided on.
    """

    expected_points: tuple[str, ...]
    covered_points: frozenset[str] = frozenset()
    probe_depth: int = 0
    max_probe_depth: int = 2
    competency_remaining_s: float = 0.0
    clarify_used: int = 0
    reprompt_count: int = 0
    redirected: bool = False


@dataclass(frozen=True)
class Decision:
    action: Action
    rule: str  # which rule fired, logged into AGENT_DECISION for audit
    covered_points: frozenset[str]
    coverage: float
    overridden: bool = False  # True if the LLM's recommendation was not followed
    use_llm_utterance: bool = False  # False -> use config text / template instead
    notes: list[str] = field(default_factory=list)
