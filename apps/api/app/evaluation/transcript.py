"""Stages 1-2 of blueprint section 11 (answer segmentation + competency mapping). Pure, no I/O.

Input is the durable event log, not a derived table: the log is the single source of truth.

DECISIONS (each one measured against the real S5 event log):
  * Segment ids are ``seg_<event seq>``. The runner's own ``segment_id`` field restarts at -s0
    after every probe, so two different answers share "q1-s0"; seq is unique.
  * A thread = every candidate TRANSCRIPT_FINAL whose ``question_id`` is a primary question of
    the competency. Probe answers carry the primary question id, so they belong to it.
  * A competency was ASKED only if an AI_RESPONSE_STARTED with action "ask_question" named one of
    its questions. A session that ended earlier leaves the rest not_assessed, not "low score".
  * Speech seconds = sum of segment durations on our audio clock (silence between segments is
    not speech).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from app.evaluation.verifier import Segment


class QuestionCfg(BaseModel):
    id: str
    competency: str
    expected_points: list[str] = Field(default_factory=list)


class EvalConfig(BaseModel):
    """The slice of ``sessions.config_snapshot`` the evaluator needs (S7 owns the full shape)."""

    rubric_version: str
    weights: dict[str, float]
    questions: list[QuestionCfg]
    rubric_levels: dict[str, str] = Field(default_factory=dict)   # competency -> level descriptors
    anchors: dict[str, str] = Field(default_factory=dict)         # competency -> anchored examples


@dataclass
class Thread:
    competency: str
    asked: bool
    segments: list[Segment] = field(default_factory=list)
    question_ids: list[str] = field(default_factory=list)
    expected_points: list[str] = field(default_factory=list)

    @property
    def speech_seconds(self) -> float:
        return sum(max(0, s.end_ms - s.start_ms) for s in self.segments) / 1000.0

    def render(self) -> str:
        """What the extraction LLM sees: candidate segments only, with their ids."""
        return "\n".join(f"[{s.id}] {s.text}" for s in self.segments)

    def question_of(self, segment_id: str) -> str | None:
        return self._qmap.get(segment_id)

    _qmap: dict[str, str] = field(default_factory=dict, repr=False)


def seg_id(seq: int) -> str:
    return f"seg_{seq}"


def build_threads(events: list[dict[str, Any]], cfg: EvalConfig) -> dict[str, Thread]:
    by_q = {q.id: q for q in cfg.questions}
    threads: dict[str, Thread] = {}
    for q in cfg.questions:
        t = threads.setdefault(q.competency, Thread(q.competency, asked=False))
        t.question_ids.append(q.id)
        for p in q.expected_points:
            if p not in t.expected_points:
                t.expected_points.append(p)

    seen_seq: set[int] = set()
    for ev in sorted(events, key=lambda e: e["seq"]):
        if ev["seq"] in seen_seq:
            continue  # an exported log may contain a duplicate: never double-count speech
        seen_seq.add(ev["seq"])
        p = ev.get("payload") or {}
        q = by_q.get(p.get("question_id"))
        if q is None:
            continue
        t = threads[q.competency]
        if ev["type"] == "AI_RESPONSE_STARTED" and p.get("action") == "ask_question":
            t.asked = True
        elif ev["type"] == "TRANSCRIPT_FINAL":
            text = (p.get("text") or "").strip()
            if not text or p.get("no_response"):
                continue
            sid = seg_id(ev["seq"])
            t.segments.append(Segment(sid, text, int(p.get("start_ms", 0)), int(p.get("end_ms", 0))))
            t._qmap[sid] = q.id
    return threads
