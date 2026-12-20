"""decide(): the pure function that owns every post-answer transition.

    decide(ctx, judgment) -> Decision

No I/O, no clock, no LLM. Replaying a session's AGENT_DECISION events through this
function must reproduce the same actions (that is the audit story).

Rule order is Section 9.5 of the blueprint. Two deliberate tightenings, both tested:
  * rule 5 requires the probe_target to be a gap that is still UNCOVERED (a probe on
    something the candidate already covered wastes the budget);
  * rule 2 when clarification is no longer allowed falls through instead of looping
    on "clarify" forever.
"""
from __future__ import annotations

from .models import Action, Decision, QuestionCtx, TurnJudgment

SUFFICIENT_DEPTH = 4
SUFFICIENT_COVERAGE = 0.60
MIN_PROBE_BUDGET_S = 60.0


def allowed_actions(q: QuestionCtx) -> set[Action]:
    allowed = {Action.NEXT}
    if q.probe_depth < q.max_probe_depth and q.competency_remaining_s >= MIN_PROBE_BUDGET_S:
        allowed.add(Action.PROBE)
    if q.clarify_used < 1:
        allowed.add(Action.CLARIFY)
    if q.reprompt_count < 2:
        allowed.add(Action.REPROMPT)
    if not q.redirected:
        allowed.add(Action.REDIRECT)
    return allowed


def coverage_of(expected: tuple[str, ...], covered: frozenset[str]) -> float:
    if not expected:
        return 1.0
    return len(covered & frozenset(expected)) / len(expected)


def decide(q: QuestionCtx, j: TurnJudgment) -> Decision:
    expected = frozenset(q.expected_points)
    # Code filters hallucinated point names (blueprint 9.7). Case-insensitive match.
    lower_map = {p.lower(): p for p in q.expected_points}
    addressed = frozenset(lower_map[p.lower()] for p in j.addressed_points if p.lower() in lower_map)
    covered = q.covered_points | addressed
    cov = coverage_of(q.expected_points, covered)
    allowed = allowed_actions(q)
    uncovered = expected - covered

    def done(action: Action, rule: str, *, notes: list[str] | None = None) -> Decision:
        rec = Action(j.recommended_action)
        overridden = action != rec and action != Action.REPEAT
        # The LLM's utterance is only valid for the action it was written for.
        use_llm = (action == rec) and action in {Action.PROBE, Action.CLARIFY, Action.REDIRECT}
        n = list(notes or [])
        if j.injection_suspected:
            n.append("injection_suspected")  # logged for reviewers; never changes the action
        return Decision(action, rule, covered, cov, overridden, use_llm, n)

    # 1. Repeat request: cached audio, no LLM text, no TTS cost.
    if j.candidate_asked_repeat:
        return done(Action.REPEAT, "R1_repeat")

    # 2. Clarification request (once per question).
    if j.candidate_asked_clarification and Action.CLARIFY in allowed:
        return done(Action.CLARIFY, "R2_clarify")

    # 3. Off-topic: one gentle redirect, then move on.
    if not j.on_topic:
        if Action.REDIRECT in allowed:
            return done(Action.REDIRECT, "R3_redirect")
        return done(Action.NEXT, "R3_off_topic_move_on")

    # 4. Sufficient: strong and broad enough that a probe wastes time.
    if j.depth >= SUFFICIENT_DEPTH and cov >= SUFFICIENT_COVERAGE:
        return done(Action.NEXT, "R4_sufficient")

    can_probe = Action.PROBE in allowed
    target = (j.probe_target or "").strip()
    target_is_open_gap = bool(target) and (target.lower() not in {c.lower() for c in covered})

    # 5. Weak answer with a concrete, still-open gap.
    if j.depth <= 2 and can_probe and target_is_open_gap:
        return done(Action.PROBE, "R5_probe_weak")

    # 6. Middling answer: probe only if the gap is a real uncovered expected point.
    if j.depth == 3 and can_probe:
        if target.lower() in {u.lower() for u in uncovered}:
            return done(Action.PROBE, "R6_probe_gap")
        return done(Action.NEXT, "R6_no_expected_gap")

    # 7. Otherwise the LLM's recommendation stands, if the guards allow it.
    rec = Action(j.recommended_action)
    if rec in allowed:
        return done(rec, "R7_llm_recommendation")

    # 8. Recommendation not allowed: code wins, LLM text is discarded.
    return done(Action.NEXT, "R8_fallback_next", notes=[f"llm_recommended_{rec.value}_not_allowed"])
