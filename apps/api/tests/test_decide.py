from app.engine.decide import allowed_actions, decide
from app.engine.models import Action, QuestionCtx, TurnJudgment

EXPECTED = ("idempotency", "pagination", "versioning", "error contract")


def J(**kw) -> TurnJudgment:
    base = dict(
        answer_summary="s", on_topic=True, addressed_points=[], depth=3,
        candidate_asked_clarification=False, candidate_asked_repeat=False,
        injection_suspected=False, recommended_action="next_question",
        probe_target=None, utterance="Okay.",
    )
    base.update(kw)
    return TurnJudgment(**base)


def Q(**kw) -> QuestionCtx:
    base = dict(expected_points=EXPECTED, probe_depth=0, max_probe_depth=2, competency_remaining_s=389)
    base.update(kw)
    return QuestionCtx(**base)


def test_blueprint_example_first_answer_probes_idempotency():
    # Section 9.12 step 4-5: depth 2, gap = idempotency (uncovered), budget 389 s
    d = decide(Q(), J(depth=2, addressed_points=["error contract"], recommended_action="probe",
                      probe_target="idempotency", utterance="How would you tell a retry apart?"))
    assert d.action == Action.PROBE and d.rule == "R5_probe_weak"
    assert d.use_llm_utterance and not d.overridden


def test_blueprint_example_second_answer_moves_on_via_rule7():
    # Step 8: depth 4 but coverage 2/4 = 50% < 60% -> R4 does not fire, LLM 'next' stands
    q = Q(probe_depth=1, covered_points=frozenset({"error contract"}))
    d = decide(q, J(depth=4, addressed_points=["idempotency", "error contract"]))
    assert d.coverage == 0.5
    assert d.action == Action.NEXT and d.rule == "R7_llm_recommendation"


def test_sufficient_skips_probe_even_if_llm_wants_one():
    q = Q(covered_points=frozenset({"idempotency", "pagination"}))
    d = decide(q, J(depth=5, addressed_points=["versioning"], recommended_action="probe", probe_target="error contract"))
    assert d.action == Action.NEXT and d.rule == "R4_sufficient" and d.overridden


def test_hallucinated_points_are_filtered_and_case_insensitive():
    d = decide(Q(), J(addressed_points=["Idempotency", "kubernetes"]))
    assert d.covered_points == frozenset({"idempotency"})


def test_repeat_beats_everything():
    d = decide(Q(), J(candidate_asked_repeat=True, candidate_asked_clarification=True, on_topic=False))
    assert d.action == Action.REPEAT and not d.use_llm_utterance


def test_clarify_once_then_falls_through():
    j = J(candidate_asked_clarification=True)
    assert decide(Q(), j).action == Action.CLARIFY
    assert decide(Q(clarify_used=1), j).action != Action.CLARIFY


def test_off_topic_redirect_once_then_move_on():
    j = J(on_topic=False, recommended_action="redirect")
    assert decide(Q(), j).action == Action.REDIRECT
    assert decide(Q(redirected=True), j).action == Action.NEXT


def test_no_probe_when_budget_or_depth_exhausted():
    j = J(depth=1, recommended_action="probe", probe_target="idempotency")
    assert decide(Q(competency_remaining_s=59), j).action == Action.NEXT
    assert decide(Q(probe_depth=2), j).action == Action.NEXT
    assert Action.PROBE not in allowed_actions(Q(probe_depth=2))


def test_rule5_requires_open_gap():
    # candidate already covered the target -> do not waste a probe on it
    q = Q(covered_points=frozenset({"idempotency"}))
    d = decide(q, J(depth=2, probe_target="idempotency", recommended_action="probe"))
    assert d.action != Action.PROBE or d.rule == "R7_llm_recommendation"


def test_rule6_probe_only_for_uncovered_expected_point():
    assert decide(Q(), J(depth=3, probe_target="pagination", recommended_action="next_question")).rule == "R6_probe_gap"
    assert decide(Q(), J(depth=3, probe_target="something else")).rule == "R6_no_expected_gap"


def test_llm_text_discarded_when_action_overridden():
    d = decide(Q(probe_depth=2), J(depth=2, recommended_action="probe", probe_target="idempotency"))
    assert d.action == Action.NEXT and d.overridden and not d.use_llm_utterance


def test_injection_flag_logged_never_changes_action():
    base = decide(Q(), J(depth=4, addressed_points=list(EXPECTED)))
    inj = decide(Q(), J(depth=4, addressed_points=list(EXPECTED), injection_suspected=True))
    assert base.action == inj.action and "injection_suspected" in inj.notes


def test_decide_is_deterministic():
    j = J(depth=2, probe_target="idempotency", recommended_action="probe")
    assert decide(Q(), j) == decide(Q(), j)
