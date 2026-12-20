"""Report schema (blueprint section 11) and the publish guard.

The guard is the last line of NFR-7 (zero unverifiable evidence): a report that cites an
evidence id that is not a verified item of its own competency list is refused, whatever the
pipeline did before.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

NOTE = "Suggestion for human review, not a hiring decision"


class UnpublishableReport(Exception):
    pass


class EvidenceOut(BaseModel):
    evidence_id: str
    polarity: Literal["positive", "negative"]
    segment_id: str
    end_segment_id: str
    quote: str
    char_start: int
    char_end: int
    start_ms: int
    end_ms: int
    span_time_approx_ms: int       # interpolated inside the segment: APPROXIMATE
    question_id: str | None = None
    rubric_signal: str = ""
    verified: bool = True


class CompetencyOut(BaseModel):
    competency_id: str
    status: str
    score: int | None = None
    confidence: str = "low"
    pass_scores: list[int] = Field(default_factory=list)
    speech_seconds: float = 0.0
    rationale: str = ""
    pass_rationales: list[str] = Field(default_factory=list)   # shown to the reviewer on disagreement
    reason: str = ""
    fabricated_dropped: int = 0
    evidence: list[EvidenceOut] = Field(default_factory=list)


class Finding(BaseModel):
    text: str
    evidence_ids: list[str] = Field(min_length=1)


class Overall(BaseModel):
    weighted_score: float | None
    recommendation: str
    scored_weight: float
    confidence: str
    note: str = NOTE


class Report(BaseModel):
    session_id: str
    rubric_version: str
    prompt_version: str
    model: dict[str, str]
    overall: Overall
    competencies: list[CompetencyOut]
    strengths: list[Finding] = Field(default_factory=list)
    gaps: list[Finding] = Field(default_factory=list)
    flags: dict
    limitations: list[str] = Field(default_factory=list)


def assert_publishable(r: Report) -> None:
    for c in r.competencies:
        ids = {e.evidence_id for e in c.evidence}
        if any(not e.verified for e in c.evidence):
            raise UnpublishableReport(f"{c.competency_id}: unverified evidence in report")
        if c.score is not None and not ids:
            raise UnpublishableReport(f"{c.competency_id}: score without evidence")
    verified = {e.evidence_id for c in r.competencies for e in c.evidence if e.verified}
    for kind, items in (("strengths", r.strengths), ("gaps", r.gaps)):
        for f in items:
            missing = [i for i in f.evidence_ids if i not in verified]
            if missing:
                raise UnpublishableReport(f"{kind} cite unverified/unknown evidence {missing}")
