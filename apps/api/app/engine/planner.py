"""Planner: time budgets and difficulty tier. Pure functions, wall-clock passed in.

Numbers come from blueprint 9.3. Worked check (T=1500 s, weights .35/.25/.25/.15):
    A = 1500 - 75 - 45 - 120 = 1260 s  ->  441 / 315 / 315 / 189 s
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

INTRO_S = 75.0
CLOSE_S = 45.0
BUFFER_FRAC = 0.08
FLOOR_S = 150.0
ASK_S = 20.0
ANSWER_S = 75.0
PROBE_S = 55.0
MIN_USEFUL_S = 90.0


@dataclass(frozen=True)
class Plan:
    available_s: float
    allocations: dict[str, float]


def _check_weights(weights: dict[str, float]) -> None:
    if not weights:
        raise ValueError("no competencies")
    total = sum(weights.values())
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"weights must sum to 1.0, got {total}")
    if any(w <= 0 for w in weights.values()):
        raise ValueError("weights must be > 0")


def allocate(
    duration_s: float,
    weights: dict[str, float],
    *,
    intro_s: float = INTRO_S,
    close_s: float = CLOSE_S,
    buffer_frac: float = BUFFER_FRAC,
    floor_s: float = FLOOR_S,
) -> Plan:
    """Initial per-competency allocation: max(floor, A*w), then scale the above-floor
    parts down proportionally if the floors pushed the sum past A."""
    _check_weights(weights)
    avail = duration_s - intro_s - close_s - buffer_frac * duration_s
    if avail <= 0:
        raise ValueError("duration too short for intro + close + buffer")
    raw = {k: max(floor_s, avail * w) for k, w in weights.items()}
    if sum(raw.values()) <= avail + 1e-9:
        return Plan(avail, raw)
    n = len(raw)
    spare = avail - n * floor_s
    if spare <= 0:
        # Floors alone exceed the budget: split evenly. Duration is too short for this many
        # competencies; the config validator should have warned the recruiter.
        return Plan(avail, {k: avail / n for k in raw})
    excess = {k: v - floor_s for k, v in raw.items()}
    factor = spare / sum(excess.values())
    return Plan(avail, {k: floor_s + e * factor for k, e in excess.items()})


def replan(
    remaining_s: float,
    weights: dict[str, float],
    coverage: dict[str, float],
    *,
    close_s: float = CLOSE_S,
    buffer_remaining_s: float = 0.0,
) -> dict[str, float]:
    """After every committed answer: R = remaining - close - buffer; split by uncovered weight."""
    _check_weights(weights)
    r = max(0.0, remaining_s - close_s - buffer_remaining_s)
    need = {k: w * (1.0 - min(1.0, max(0.0, coverage.get(k, 0.0)))) for k, w in weights.items()}
    total = sum(need.values())
    if total <= 0:
        return {k: 0.0 for k in weights}
    return {k: r * v / total for k, v in need.items()}


def question_cost_s(probes: int) -> float:
    return ASK_S + ANSWER_S + PROBE_S * probes


class CompetencyPlan(StrEnum):
    FULL = "full"                      # anchor + follow-on allowed
    SKIP_FOLLOWONS = "skip_followons"  # anchor already asked, little time left
    ANCHOR_ONLY = "anchor_only"        # anchor not asked yet, ask it with max_probe_depth = 0
    NOT_ASSESSED = "not_assessed"      # no time at all; reported as missing, never scored low


def competency_plan(remaining_alloc_s: float, anchor_asked: bool, total_remaining_s: float) -> CompetencyPlan:
    if anchor_asked:
        return CompetencyPlan.SKIP_FOLLOWONS if remaining_alloc_s < MIN_USEFUL_S else CompetencyPlan.FULL
    if total_remaining_s < ASK_S + ANSWER_S:  # cannot even fit ask + one answer
        return CompetencyPlan.NOT_ASSESSED
    return CompetencyPlan.ANCHOR_ONLY if remaining_alloc_s < MIN_USEFUL_S else CompetencyPlan.FULL


def followon_tier(depths: list[int]) -> int:
    """Tier for the follow-on primary question (anchor is tier 2).

    last depth >= 4              -> tier 3
    depth <= 2 twice in a row    -> tier 1
    otherwise                    -> tier 2 (repeat difficulty)
    """
    if not depths:
        return 2
    if depths[-1] >= 4:
        return 3
    if len(depths) >= 2 and depths[-1] <= 2 and depths[-2] <= 2:
        return 1
    return 2


def should_complete(active_elapsed_s: float, duration_s: float, close_s: float = CLOSE_S) -> bool:
    """Hard stop. `active_elapsed_s` must exclude paused time (pause-aware clock)."""
    return active_elapsed_s >= duration_s - close_s
