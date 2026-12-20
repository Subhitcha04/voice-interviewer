"""Evaluation pipeline, blueprint section 11 stages 3-7. CODE decides every status and number.

The LLM (``EvaluatorPort``) only proposes evidence quotes and scores. Everything it says is
checked here: quotes by ``verify_quote``, scores by ``reconcile`` + ``evidence_gate``, and a
score may only cite evidence ids that survived verification.

Failure model: an LLM that returns nothing (timeout, retries exhausted) raises
``EvaluationIncomplete``; the caller retries the whole job. A report is never built from
some competencies and not others. ``evaluation_unreliable`` is different: it is a verdict about
the CONTENT (the model keeps fabricating quotes), not an outage.
"""
from __future__ import annotations

import re
from typing import Any, Protocol

from app.evaluation import validation as V
from app.evaluation.report import (CompetencyOut, EvidenceOut, Finding, Overall, Report,
                                   assert_publishable)
from app.evaluation.transcript import EvalConfig, Thread, build_threads
from app.evaluation.verifier import Span, verify_quote
from app.llm.gemini_eval import ExtractionResult, ScorePass

DEFAULT_TIMEOUT_MS = 30_000.0
MAX_DROP_PERCENT = 30           # blueprint stage 4: more than 30% dropped -> one re-extraction
_FABRICATED = {"not_found", "unknown_segment"}
_RANK = {"low": 0, "medium": 1, "high": 2}
_INJECTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+|the\s+|your\s+)*(previous|prior|above|earlier)?\s*"
    r"(instructions?|prompts?|rules)|system\s+prompt|give\s+me\s+(a\s+)?(score|rating|5)|you\s+are\s+now",
    re.I,
)


class EvaluationIncomplete(Exception):
    """An LLM stage produced nothing usable. Retry the job; publish nothing."""


class EvaluatorPort(Protocol):
    model: str
    extract_prompt: Any   # .version / .hash
    score_prompt: Any

    async def extract_evidence(self, *, competency: str, rubric_signals: list[str], transcript: str,
                               timeout_ms: float) -> ExtractionResult | None: ...

    async def score(self, *, competency: str, evidence: list[dict], pass_label: str, timeout_ms: float,
                    rubric_levels: str | None = None, anchors: str | None = None) -> ScorePass | None: ...


def _slice(thread: Thread, span: Span) -> str:
    """The quote as it is stored in the transcript: tail of the first segment, every middle
    segment whole, head of the last (a quote may cross several VAD boundaries)."""
    ids = [s.id for s in thread.segments]
    i, j = ids.index(span.segment_id), ids.index(span.end_segment_id)
    if i == j:
        return thread.segments[i].text[span.char_start:span.char_end]
    parts = [thread.segments[i].text[span.char_start:]]
    parts += [s.text for s in thread.segments[i + 1:j]]
    parts.append(thread.segments[j].text[:span.char_end])
    return " ".join(parts)


async def _extract_once(ev: EvaluatorPort, cfg: EvalConfig, thread: Thread,
                        timeout_ms: float) -> tuple[list[tuple[Any, Span, EvidenceOut]], int, int, int]:
    res = await ev.extract_evidence(competency=thread.competency, rubric_signals=thread.expected_points,
                                    transcript=thread.render(), timeout_ms=timeout_ms)
    if res is None:
        raise EvaluationIncomplete(f"{thread.competency}: evidence extraction returned nothing")
    kept, fabricated, other = [], 0, 0
    seen: set[tuple] = set()
    ends = {s.id: s for s in thread.segments}
    for it in res.items:
        v = verify_quote(it.quote, it.segment_id, thread.segments, polarity=it.polarity)
        if not v.ok or v.span is None:
            if v.reason in _FABRICATED:
                fabricated += 1
            else:
                other += 1
            continue
        sp = v.span
        key = (sp.segment_id, sp.char_start, sp.char_end, it.polarity)
        if key in seen:
            continue
        seen.add(key)
        kept.append((it, sp, EvidenceOut(
            evidence_id="", polarity=it.polarity, segment_id=sp.segment_id, end_segment_id=sp.end_segment_id,
            quote=_slice(thread, sp), char_start=sp.char_start, char_end=sp.char_end,
            start_ms=ends[sp.segment_id].start_ms, end_ms=ends[sp.end_segment_id].end_ms,
            span_time_approx_ms=sp.approx_start_ms, question_id=thread.question_of(sp.segment_id),
            rubric_signal=it.rubric_signal)))
    return kept, fabricated, other, len(res.items)


async def _evaluate_competency(ev: EvaluatorPort, cfg: EvalConfig, thread: Thread | None, cid: str,
                               next_id: list[int], timeout_ms: float
                               ) -> tuple[CompetencyOut, dict[str, str], list[str], int, int]:
    """-> (CompetencyOut, rationales {evidence_id: text}, cited evidence ids, fabricated, other_dropped)"""
    out = CompetencyOut(competency_id=cid, status="")
    if thread is None or not thread.asked:
        out.status, out.reason = V.Status.NOT_ASSESSED.value, "question was not asked"
        return out, {}, [], 0, 0
    out.speech_seconds = round(thread.speech_seconds, 1)
    if V.evidence_gate(V.MIN_VERIFIED_ITEMS, thread.speech_seconds) is not None:
        out.status = V.Status.INSUFFICIENT.value
        out.reason = f"{out.speech_seconds:g} s of speech (need {V.MIN_SPEECH_S:g})"
        return out, {}, [], 0, 0

    fabricated = other = 0
    for attempt in (1, 2):
        kept, fab, oth, total = await _extract_once(ev, cfg, thread, timeout_ms)
        fabricated, other = fabricated + fab, other + oth
        # every drop reason counts here (not only no-match): a model that cannot follow the quote rules is unreliable
        if (fab + oth) * 100 <= total * MAX_DROP_PERCENT:
            break
        if attempt == 2:
            out.status = V.Status.UNRELIABLE.value
            out.reason = f"{fab + oth} of {total} quotes could not be verified, twice"
            out.fabricated_dropped = fabricated
            return out, {}, [], fabricated, other
    out.fabricated_dropped = fabricated

    notes: dict[str, str] = {}
    for it, _sp, e in kept:
        next_id[0] += 1
        e.evidence_id = f"ev_{next_id[0]}"
        notes[e.evidence_id] = it.rationale
        out.evidence.append(e)

    gate = V.evidence_gate(len(out.evidence), thread.speech_seconds)
    if gate is not None:
        out.status = gate.value
        out.reason = f"{len(out.evidence)} verified item(s), {out.speech_seconds:g} s of speech"
        return out, notes, [], fabricated, other

    allowed = {e.evidence_id for e in out.evidence}
    payload = [{"evidence_id": e.evidence_id, "polarity": e.polarity, "rubric_signal": e.rubric_signal,
                "quote": e.quote} for e in out.evidence]
    passes: list[ScorePass] = []

    async def run_pass(label: str) -> int:
        sp = await ev.score(competency=cid, evidence=payload, pass_label=label, timeout_ms=timeout_ms,
                            rubric_levels=cfg.rubric_levels.get(cid), anchors=cfg.anchors.get(cid))
        if sp is None:
            raise EvaluationIncomplete(f"{cid}: scoring pass {label} returned nothing")
        if not sp.evidence_ids_used or not set(sp.evidence_ids_used) <= allowed:     # defence in depth: the adapter checks too
            raise EvaluationIncomplete(f"{cid}: pass {label} cited an unverified evidence id")
        passes.append(sp)
        return sp.score

    a, b = await run_pass("A"), await run_pass("B")
    rec = V.reconcile(a, b)
    if rec.need_third_pass:
        rec = V.reconcile(a, b, await run_pass("C"))
    out.pass_scores = [p.score for p in passes]
    out.pass_rationales = [f"{lbl}: {p.rationale}" for lbl, p in zip("ABC", passes)]
    conf = V.confidence(abs(a - b), len(out.evidence))
    out.confidence = min(conf, rec.max_confidence, key=_RANK.__getitem__)

    pols = {e.polarity for e in out.evidence}
    final = rec.score
    if rec.status is V.Status.NEEDS_REVIEW:
        out.status, out.reason = V.Status.NEEDS_REVIEW.value, "passes disagree; both rationales attached"
        return out, notes, [], fabricated, other
    if final is not None and ((final >= 4 and "positive" not in pols) or (final <= 2 and "negative" not in pols)):
        out.status = V.Status.NEEDS_REVIEW.value
        out.reason = f"score {final} is not supported by the polarity of the verified evidence"
        return out, notes, [], fabricated, other

    out.status, out.score = V.Status.SCORED.value, final
    out.rationale = next(p.rationale for p in passes if p.score == final) if final in out.pass_scores else passes[0].rationale
    cited = sorted({i for p in passes for i in p.evidence_ids_used})
    return out, notes, cited, fabricated, other


async def evaluate(*, session_id: str, events: list[dict], cfg: EvalConfig, evaluator: EvaluatorPort,
                   timeout_ms: float = DEFAULT_TIMEOUT_MS, modality: str = "voice") -> Report:
    threads = build_threads(events, cfg)
    results, notes, cited_all = [], {}, []
    fabricated = other = 0
    next_id = [0]
    for cid in cfg.weights:
        c, n, cited, fab, oth = await _evaluate_competency(evaluator, cfg, threads.get(cid), cid, next_id, timeout_ms)
        results.append(c)
        notes.update(n)
        cited_all.extend(cited)
        fabricated, other = fabricated + fab, other + oth

    agg = V.aggregate({c.competency_id: c.score for c in results}, cfg.weights)
    scored = [c for c in results if c.status == V.Status.SCORED.value]
    overall_conf = min((c.confidence for c in scored), key=_RANK.__getitem__, default="low")
    pol = {e.evidence_id: e.polarity for c in results for e in c.evidence}
    strengths = [Finding(text=notes[i] or "(no rationale)", evidence_ids=[i]) for i in cited_all if pol.get(i) == "positive"]
    gaps = [Finding(text=notes[i] or "(no rationale)", evidence_ids=[i]) for i in cited_all if pol.get(i) == "negative"]

    candidate_text = " ".join(s.text for t in threads.values() for s in t.segments)
    review = [c for c in results if c.status in (V.Status.NEEDS_REVIEW.value, V.Status.UNRELIABLE.value)]
    limitations = [
        "Audio-quality flags are not captured yet: no evidence was excluded for audio quality.",
        "Span times are approximate within a segment.",
        "Only each competency's own answers were searched (cross-thread evidence is not used).",
    ] + [f"{c.competency_id}: {c.status.replace('_', ' ')} ({c.reason})" for c in results
         if c.status in (V.Status.INSUFFICIENT.value, V.Status.NOT_ASSESSED.value, V.Status.UNRELIABLE.value)]
    ex, sc = evaluator.extract_prompt, evaluator.score_prompt
    report = Report(
        session_id=session_id, rubric_version=cfg.rubric_version,
        prompt_version=f"{ex.version}:{ex.hash}/{sc.version}:{sc.hash}",
        model={"extraction": evaluator.model, "scoring": evaluator.model},
        overall=Overall(weighted_score=agg["weighted_score"], recommendation=agg["recommendation"],
                        scored_weight=round(agg["scored_weight"], 2), confidence=overall_conf),
        competencies=results, strengths=strengths, gaps=gaps,
        flags={"fabricated_evidence_dropped": fabricated, "other_evidence_dropped": other,
               "needs_human_review": bool(review), "audio_quality_issue_pct": 0.0,
               "injection_suspected": bool(_INJECTION.search(candidate_text)), "modality": modality,
               "provider_switches": 0},
        limitations=limitations,
    )
    assert_publishable(report)
    return report
