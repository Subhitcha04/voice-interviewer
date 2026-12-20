"""S6: job-level behaviour that needs no database (MemoryEvalStore)."""
from __future__ import annotations

import pytest

from app.evaluation.pipeline import EvaluationIncomplete
from app.jobs.eval_worker import MemoryEvalStore, process_job
from tests.eval_fakes import events, good_evaluator, snapshot

P = {"session_id": "s1", "rubric_version": "r1"}


def store(evts=None, snap=None) -> MemoryEvalStore:
    return MemoryEvalStore({"s1": evts or events()}, {"s1": snap or snapshot()})


async def test_job_publishes_one_report():
    s, ev = store(), good_evaluator()
    assert await process_job(P, s, ev) == "done"
    assert list(s.reports) == [("s1", "r1")]


async def test_rerun_is_a_noop_with_zero_llm_calls():
    s, ev = store(), good_evaluator()
    await process_job(P, s, ev)
    first = s.reports[("s1", "r1")].model_dump_json()
    calls = len(ev.extract_calls) + len(ev.score_calls)
    assert calls > 0
    assert await process_job(P, s, ev) == "skipped"
    assert len(ev.extract_calls) + len(ev.score_calls) == calls
    assert s.reports[("s1", "r1")].model_dump_json() == first and len(s.reports) == 1


async def test_partial_llm_failure_publishes_nothing():
    s, ev = store(), good_evaluator()
    ev.score_fn["obs"] = lambda label, e: None       # api succeeds, obs fails
    with pytest.raises(EvaluationIncomplete):
        await process_job(P, s, ev)
    assert s.reports == {}
    # and a later healthy retry still works
    assert await process_job(P, s, good_evaluator()) == "done"


async def test_session_without_completion_is_not_evaluated():
    s = store(evts=[e for e in events() if e["type"] != "SESSION_COMPLETED"])
    ev = good_evaluator()
    with pytest.raises(ValueError):
        await process_job(P, s, ev)
    assert not ev.extract_calls and s.reports == {}


async def test_rubric_version_mismatch_is_refused():
    with pytest.raises(ValueError):
        await process_job({"session_id": "s1", "rubric_version": "r2"}, store(), good_evaluator())


async def test_malformed_config_snapshot_is_refused_before_any_llm_call():
    ev = good_evaluator()
    with pytest.raises(ValueError):                  # pydantic ValidationError is a ValueError
        await process_job(P, store(snap={"rubric_version": "r1"}), ev)
    assert not ev.extract_calls
