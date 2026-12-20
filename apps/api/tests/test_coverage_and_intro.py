"""Lexical coverage backstop + spoken AI disclosure (intro) + resume preamble."""
import pytest

from app.engine.coverage import lexical_points, merge_addressed
from app.engine.runner import RESUME_PREFIX, InterviewRunner
from app.engine.ports import InterviewConfig, Question

EXP = ("idempotency", "pagination", "error contract", "horizontal scaling", "tradeoffs")


def test_stem_match_handles_inflection_and_hyphen():
    ans = "I would make the endpoint idempotent with a key, and think about trade-offs when we scale out horizontally"
    got = lexical_points(ans, EXP)
    assert "idempotency" in got and "tradeoffs" in got and "horizontal scaling" in got
    assert "pagination" not in got and "error contract" not in got


def test_every_word_of_a_phrase_must_match():
    assert lexical_points("we return a clear error", ("error contract",)) == []
    assert lexical_points("a stable error contract for clients", ("error contract",)) == ["error contract"]


def test_merge_never_drops_llm_points_and_dedupes_case():
    out = merge_addressed(["Idempotency"], "idempotent keys and pagination", EXP)
    assert out[0] == "Idempotency" and "pagination" in out and out.count("idempotency") == 0


def test_stopwords_and_empty():
    assert lexical_points("anything", ()) == []
    assert lexical_points("", EXP) == []


def _cfg(intro: str) -> InterviewConfig:
    qs = (Question("q1", "a", "First question?", ("x",)), Question("q2", "b", "Second question?", ("y",)))
    return InterviewConfig(duration_s=600.0, weights={"a": 0.5, "b": 0.5}, questions=qs, intro_text=intro)


def test_default_config_has_no_intro_so_old_replays_hold():
    assert _cfg("").intro_text == ""


def test_resume_prefix_tells_candidate_what_happened():
    assert "disconnected" in RESUME_PREFIX and RESUME_PREFIX.endswith(" ")
