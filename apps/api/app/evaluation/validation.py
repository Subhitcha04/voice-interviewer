"""Score validation + aggregation (blueprint section 11, stages 6-7). Pure functions.

LLM scoring happens elsewhere; code decides what is accepted. Missing evidence is a
STATE ("insufficient_evidence", "not_assessed"), never a low score.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

MIN_VERIFIED_ITEMS = 2
MIN_SPEECH_S = 45.0
MIN_SCORED_WEIGHT = 0.60
ADVANCE_AT = 3.8
REVIEW_AT = 3.0


class Status(StrEnum):
    SCORED = "scored"
    INSUFFICIENT = "insufficient_evidence"
    NOT_ASSESSED = "not_assessed"
    NEEDS_REVIEW = "needs_human_review"
    UNRELIABLE = "evaluation_unreliable"


def evidence_gate(verified_items: int, speech_seconds: float, asked: bool = True) -> Status | None:
    """Return a terminal non-score status, or None if scoring may proceed."""
    if not asked:
        return Status.NOT_ASSESSED
    if verified_items < MIN_VERIFIED_ITEMS or speech_seconds < MIN_SPEECH_S:
        return Status.INSUFFICIENT
    return None


@dataclass(frozen=True)
class Reconciled:
    status: Status
    score: int | None
    max_confidence: str  # "high" | "medium" | "low" cap implied by agreement
    need_third_pass: bool = False


def reconcile(a: int, b: int, c: int | None = None) -> Reconciled:
    """Two independent passes. Conservative on disagreement."""
    d = abs(a - b)
    if d == 0:
        return Reconciled(Status.SCORED, a, "high")
    if d == 1:
        return Reconciled(Status.SCORED, min(a, b), "medium")
    # Disagreement >= 2
    if c is None:
        return Reconciled(Status.SCORED, None, "low", need_third_pass=True)
    # Third pass resolves the split only if it lands within 1 of at least one original pass
    # (the blueprint's "still >= 2 apart" is ambiguous; this is my reading). Score = the
    # lowest value among the agreeing ones, i.e. conservative. Confidence stays "low".
    agreeing = [x for x in (a, b) if abs(x - c) <= 1]
    if not agreeing:
        # Three passes, no two agree: provisional median shown, a human must decide.
        return Reconciled(Status.NEEDS_REVIEW, sorted([a, b, c])[1], "low")
    return Reconciled(Status.SCORED, min(min(agreeing), c), "low")


def confidence(pass_agreement: int, verified_items: int) -> str:
    """high = agreement 0 and >= 4 items; medium = agreement <= 1 and >= 2 items; else low."""
    if pass_agreement == 0 and verified_items >= 4:
        return "high"
    if pass_agreement <= 1 and verified_items >= 2:
        return "medium"
    return "low"


def aggregate(scores: dict[str, int | None], weights: dict[str, float]) -> dict:
    """Weighted mean over SCORED competencies only, weights re-normalised.

    If scored weights cover < 60% of the total the recommendation is insufficient_evidence.
    """
    scored = {k: s for k, s in scores.items() if s is not None}
    covered_weight = sum(weights[k] for k in scored)
    total_weight = sum(weights.values())
    if not scored or covered_weight / total_weight < MIN_SCORED_WEIGHT:
        return {"weighted_score": None, "recommendation": "insufficient_evidence", "scored_weight": covered_weight / total_weight}
    mean = sum(scored[k] * weights[k] for k in scored) / covered_weight
    mean = round(mean, 2)
    rec = "advance" if mean >= ADVANCE_AT else "review" if mean >= REVIEW_AT else "do_not_advance"
    return {"weighted_score": mean, "recommendation": rec, "scored_weight": round(covered_weight / total_weight, 2)}
