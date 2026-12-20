import itertools

import pytest

from app.engine.planner import (
    CompetencyPlan, allocate, competency_plan, followon_tier, question_cost_s, replan, should_complete,
)

W = {"api": 0.35, "db": 0.25, "ops": 0.25, "comm": 0.15}


def test_blueprint_worked_example():
    p = allocate(1500, W)
    assert p.available_s == pytest.approx(1260)
    assert [round(p.allocations[k]) for k in W] == [441, 315, 315, 189]


@pytest.mark.parametrize("dur", [360, 600, 900, 1500, 2700])
def test_sum_never_exceeds_available_and_floor_respected_when_feasible(dur):
    p = allocate(dur, W)
    assert sum(p.allocations.values()) <= p.available_s + 1e-6
    if p.available_s >= 4 * 150:
        assert all(v >= 150 - 1e-6 for v in p.allocations.values())


def test_floors_push_sum_over_then_scale_down():
    # 600 s: A = 600-75-45-48 = 432; floors 4*150 = 600 > 432 -> even split (floors infeasible)
    p = allocate(600, W)
    assert all(v == pytest.approx(432 / 4) for v in p.allocations.values())


def test_scaling_branch_keeps_floor_and_hits_budget():
    # 3 competencies, A big enough for floors but a heavy weight overshoots
    p = allocate(900, {"a": 0.7, "b": 0.2, "c": 0.1})  # A = 900-120-72 = 708
    assert sum(p.allocations.values()) == pytest.approx(708)
    assert all(v >= 150 - 1e-6 for v in p.allocations.values())


def test_bad_weights_rejected():
    with pytest.raises(ValueError):
        allocate(1500, {"a": 0.5, "b": 0.4})


def test_replan_splits_by_uncovered_weight():
    r = replan(600, {"a": 0.5, "b": 0.5}, {"a": 1.0, "b": 0.0})
    assert r["a"] == 0 and r["b"] == pytest.approx(600 - 45)


def test_replan_all_covered():
    assert replan(600, {"a": 1.0}, {"a": 1.0}) == {"a": 0.0}


def test_question_cost():
    assert question_cost_s(2) == 205  # blueprint: anchor with 2 probes ~205 s


@pytest.mark.parametrize(
    "alloc,asked,total,expected",
    [
        (200, True, 900, CompetencyPlan.FULL),
        (60, True, 900, CompetencyPlan.SKIP_FOLLOWONS),
        (60, False, 900, CompetencyPlan.ANCHOR_ONLY),
        (200, False, 900, CompetencyPlan.FULL),
        (60, False, 80, CompetencyPlan.NOT_ASSESSED),
    ],
)
def test_competency_plan(alloc, asked, total, expected):
    assert competency_plan(alloc, asked, total) == expected


def test_tier_rules():
    assert followon_tier([]) == 2
    assert followon_tier([4]) == 3
    assert followon_tier([2]) == 2           # one weak answer is not enough
    assert followon_tier([2, 2]) == 1
    assert followon_tier([5, 2]) == 2


def test_hard_stop_is_pause_aware_by_contract():
    assert not should_complete(1454, 1500)
    assert should_complete(1455, 1500)
