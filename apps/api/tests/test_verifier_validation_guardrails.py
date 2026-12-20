import pytest

from app.agent.guardrails import TEMPLATES, check_utterance, leaked_points
from app.evaluation.validation import Status, aggregate, confidence, evidence_gate, reconcile
from app.evaluation.verifier import Segment, verify_quote

SEG39 = Segment("seg_39", "I'd use POST slash payments, and return 201 with the payment ID. If the client retries, um, "
                "we could check if the same payment already exists by amount and user… and return that one.", 192400, 211000)
SEG41 = Segment("seg_41", "Right, the client should send an idempotency key in a header, we store it with the response, "
                "unique constraint on it, and a retry with the same key gets the stored response instead of a new charge. "
                "Keys expire after maybe 24 hours.", 232000, 260300)
THREAD = [SEG39, SEG41]


def test_verbatim_quote_verifies_with_offsets():
    q = "a retry with the same key gets the stored response instead of a new charge"
    v = verify_quote(q, "seg_41", THREAD)
    assert v.ok and v.span.segment_id == "seg_41"
    assert SEG41.text[v.span.char_start:v.span.char_end].lower().endswith("new charge")
    assert 232000 <= v.span.approx_start_ms <= 260300


def test_fillers_and_punctuation_do_not_break_match():
    # transcript has "retries, um, we could check"; quote omits the filler and punctuation
    q = "If the client retries we could check if the same payment already exists"
    v = verify_quote(q, "seg_39", THREAD)
    assert v.ok
    # offsets still point into the ORIGINAL text, filler included
    assert "um" in SEG39.text[v.span.char_start:v.span.char_end]


def test_fabricated_quote_rejected():
    v = verify_quote("I would absolutely use a distributed lock with redis to guarantee exactly once", "seg_41", THREAD)
    assert not v.ok and v.reason == "not_found"


def test_paraphrase_is_not_a_quote():
    v = verify_quote("the candidate said they would store the idempotency key with the response", "seg_41", THREAD)
    assert not v.ok


def test_quote_spanning_segment_boundary():
    a = Segment("a", "we store the key with the response and then", 0, 4000)
    b = Segment("b", "a retry returns the stored response without charging again", 4000, 9000)
    v = verify_quote("with the response and then a retry returns the stored response", "a", [a, b])
    assert v.ok and (v.span.segment_id, v.span.end_segment_id) == ("a", "b")


def test_quote_too_short_or_too_long():
    assert verify_quote("same key", "seg_41", THREAD).reason == "quote_length"
    assert verify_quote("word " * 61, "seg_41", THREAD).reason == "quote_length"


def test_unknown_segment():
    assert verify_quote("a retry with the same key gets the stored response", "seg_99", THREAD).reason == "unknown_segment"


def test_wrong_segment_cited_but_adjacent_ok_far_rejected():
    far = Segment("c", "completely unrelated filler content here for padding purposes", 0, 1000)
    # quote lives in seg_41; cite seg_39 (adjacent) -> tolerated with note
    q = "a retry with the same key gets the stored response instead of a new charge"
    v = verify_quote(q, "seg_39", THREAD)
    assert v.ok and "found_in_adjacent_segment" in v.notes
    # cite a segment that is 2 away -> rejected
    v2 = verify_quote(q, "seg_39", [SEG39, far, SEG41])
    assert not v2.ok


def test_negative_evidence_on_flagged_audio_rejected():
    bad = Segment("x", SEG39.text, 0, 1000, quality_issue=True)
    q = "we could check if the same payment already exists by amount and user"
    assert verify_quote(q, "x", [bad], polarity="positive").ok
    assert verify_quote(q, "x", [bad], polarity="negative").reason == "negative_on_low_quality_audio"


# ---- validation ----
def test_evidence_gate():
    assert evidence_gate(1, 100) == Status.INSUFFICIENT
    assert evidence_gate(3, 30) == Status.INSUFFICIENT
    assert evidence_gate(3, 60) is None
    assert evidence_gate(0, 0, asked=False) == Status.NOT_ASSESSED


def test_reconcile():
    assert reconcile(4, 4).score == 4 and reconcile(4, 4).max_confidence == "high"
    r = reconcile(4, 3)
    assert r.score == 3 and r.max_confidence == "medium"
    assert reconcile(5, 2).need_third_pass
    assert reconcile(5, 1, 3).status == Status.NEEDS_REVIEW      # third pass agrees with neither
    r3 = reconcile(5, 2, 4)                                      # third pass agrees with 5 -> min(5,4)
    assert (r3.status, r3.score, r3.max_confidence) == (Status.SCORED, 4, "low")
    assert reconcile(4, 2, 3).score == 2                         # agrees with both -> conservative


def test_confidence():
    assert confidence(0, 4) == "high" and confidence(1, 2) == "medium" and confidence(2, 6) == "low"


def test_aggregate_renormalises_and_gates():
    w = {"a": 0.5, "b": 0.3, "c": 0.2}
    agg = aggregate({"a": 4, "b": 3, "c": None}, w)
    assert agg["weighted_score"] == pytest.approx((4 * .5 + 3 * .3) / .8, abs=0.01)
    assert agg["recommendation"] in {"advance", "review"}
    assert aggregate({"a": 4, "b": None, "c": None}, w)["recommendation"] == "insufficient_evidence"  # 50% < 60%
    assert aggregate({"a": 5, "b": 5, "c": 5}, w)["recommendation"] == "advance"
    assert aggregate({"a": 2, "b": 2, "c": 2}, w)["recommendation"] == "do_not_advance"


# ---- guardrails ----
EXP = ["idempotency", "pagination", "versioning", "error contract"]


def test_leak_filter():
    u = "Have you considered idempotency and pagination here?"
    assert set(leaked_points(u, EXP, "I'd return 201")) == {"idempotency", "pagination"}
    assert not check_utterance(u, "probe", EXP, "I'd return 201").ok
    # candidate already said it -> not a leak
    assert check_utterance(u, "probe", EXP, "I'd add idempotency and pagination").ok


def test_probe_must_be_question_and_short():
    assert check_utterance("Tell me more.", "probe", EXP, "").reason == "not_a_question"
    assert check_utterance("word " * 50 + "?", "probe", EXP, "").reason == "too_long"
    assert check_utterance("Okay, thanks.", "redirect", EXP, "").ok


def test_templates_never_name_expected_points():
    for t in TEMPLATES.values():
        assert not leaked_points(t, EXP, "")
