"""Scripted evaluator + event-log builders for the S6 tests. No network, no clock."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Callable

from app.evaluation.transcript import EvalConfig, QuestionCfg
from app.llm.gemini_eval import EvidenceItem, ExtractionResult, ScorePass

API_TEXT = (
    "I would store an idempotency key with a unique constraint so a retry with the same key "
    "returns the stored response instead of a new charge. Then I would put the payment call and "
    "the key insert in one database transaction. Before that I used to check if the same payment "
    "already exists by amount and user."
)
OBS_TEXT = "I would add metrics and dashboards for latency and error rate on every service."

Q_API, Q_OBS = "q_api", "q_obs"


def cfg(weights=None) -> EvalConfig:
    return EvalConfig(
        rubric_version="r1",
        weights=weights or {"api": 0.6, "obs": 0.4},
        questions=[
            QuestionCfg(id=Q_API, competency="api", expected_points=["idempotency", "transactions"]),
            QuestionCfg(id=Q_OBS, competency="obs", expected_points=["metrics"]),
        ],
    )


def events(*, api_text=API_TEXT, api_secs=60, obs_text=OBS_TEXT, obs_secs=60, ask_obs=True, api_parts=None) -> list[dict]:
    """A minimal real-shaped log. seq values are what the pipeline derives segment ids from."""
    ev: list[dict] = []

    def add(type_, payload):
        ev.append({"seq": len(ev) + 1, "type": type_, "payload": payload})

    add("SESSION_STARTED", {})
    add("AI_RESPONSE_STARTED", {"action": "ask_question", "question_id": Q_API, "text": "Q"})
    parts = api_parts or [api_text]
    for i, p in enumerate(parts):
        add("TRANSCRIPT_FINAL", {"segment_id": f"{Q_API}-s0", "text": p, "question_id": Q_API,
                                 "start_ms": i * 100_000, "end_ms": i * 100_000 + api_secs * 1000 // len(parts)})
    if ask_obs:
        add("AI_RESPONSE_STARTED", {"action": "ask_question", "question_id": Q_OBS, "text": "Q"})
        add("TRANSCRIPT_FINAL", {"segment_id": f"{Q_OBS}-s0", "text": obs_text, "question_id": Q_OBS,
                                 "start_ms": 500_000, "end_ms": 500_000 + obs_secs * 1000})
    add("SESSION_COMPLETED", {})
    return ev


def item(quote: str, pol="positive", seg="seg_3", signal="idempotency") -> EvidenceItem:
    return EvidenceItem(segment_id=seg, quote=quote, polarity=pol, rubric_signal=signal, rationale="r")


GOOD_POS = "a retry with the same key returns the stored response instead of a new charge"
GOOD_POS2 = "put the payment call and the key insert in one database transaction"
GOOD_NEG = "check if the same payment already exists by amount and user"
FABRICATED = "I implemented exactly once delivery with a distributed consensus protocol"


class FakeEvaluator:
    """extract[comp] = list of ExtractionResult|None, consumed one per call (last repeats).
    score[comp] = fn(pass_label, evidence) -> ScorePass|None."""

    model = "fake-model"

    def __init__(self, extract: dict, score: dict[str, Callable] | None = None) -> None:
        self.extract = {k: list(v) for k, v in extract.items()}
        self.score_fn = score or {}
        self.extract_calls: list[dict] = []
        self.score_calls: list[dict] = []
        self.extract_prompt = SimpleNamespace(version="eval-extract-1", hash="aaaaaaaaaaaa")
        self.score_prompt = SimpleNamespace(version="eval-score-1", hash="bbbbbbbbbbbb")

    async def extract_evidence(self, *, competency, rubric_signals, transcript, timeout_ms):
        self.extract_calls.append({"competency": competency, "transcript": transcript})
        seq = self.extract[competency]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    async def score(self, *, competency, evidence, pass_label, timeout_ms, rubric_levels=None, anchors=None):
        self.score_calls.append({"competency": competency, "pass": pass_label, "evidence": evidence})
        return self.score_fn[competency](pass_label, evidence)


def ids(evidence) -> list[str]:
    return [e["evidence_id"] for e in evidence]


def sp(score: int, evidence, text="because") -> ScorePass:
    return ScorePass(score=score, evidence_ids_used=ids(evidence)[:1], rationale=f"{text} {score}")


def same(score: int):
    return lambda label, ev: sp(score, ev)


def by_pass(**scores: int):
    """by_pass(A=4, B=2, C=3)"""
    return lambda label, ev: sp(scores[label.upper()], ev, text=label)


def extraction(*items: EvidenceItem) -> ExtractionResult:
    return ExtractionResult(items=list(items))


def snapshot(**kw) -> dict:
    return cfg(**kw).model_dump()


def good_evaluator() -> FakeEvaluator:
    api = extraction(item(GOOD_POS), item(GOOD_POS2, signal="transactions"), item(GOOD_NEG, "negative"),
                     item("unique constraint so a retry with the same key"))
    obs = extraction(item("add metrics and dashboards for latency", seg="seg_5", signal="metrics"),
                     item("latency and error rate on every service", seg="seg_5", signal="metrics"))
    return FakeEvaluator({"api": [api], "obs": [obs]}, {"api": same(4), "obs": same(3)})
