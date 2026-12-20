"""Output guardrails for live LLM utterances (blueprint 9.10).

Fallback templates are deliberately generic: a template that named the probe target
would leak the very expected point the filter is protecting.
"""
from __future__ import annotations

from dataclasses import dataclass

MAX_UTTERANCE_WORDS = 45

TEMPLATES = {
    "probe": "Can you go deeper on how you'd handle that?",
    "clarify_question": "Let me rephrase: could you walk me through your approach in your own words?",
    "redirect": "Let's bring it back to the question. Could you answer it from your own experience?",
    "reprompt_unclear": "Sorry, I didn't catch that. Could you say it again?",
    "reprompt_unclear_2": "The audio is a bit unclear. Could you try speaking a little closer to the mic?",
    "no_feedback": "I can't share results, but the hiring team will review the interview.",
    "nudge_20s": "Take your time. Would you like me to repeat or rephrase the question?",
    "nudge_45s": "Would you like to move on to the next question?",
}


@dataclass(frozen=True)
class Check:
    ok: bool
    reason: str = ""


def leaked_points(utterance: str, expected_points: list[str] | tuple[str, ...], answer_text: str) -> list[str]:
    u, a = utterance.lower(), answer_text.lower()
    return [p for p in expected_points if p.lower() in u and p.lower() not in a]


def check_utterance(
    utterance: str,
    action: str,
    expected_points: list[str] | tuple[str, ...],
    answer_text: str,
) -> Check:
    """Reject -> caller substitutes TEMPLATES[action]."""
    if not utterance.strip():
        return Check(False, "empty")
    if len(utterance.split()) > MAX_UTTERANCE_WORDS:
        return Check(False, "too_long")
    if action in ("probe", "clarify_question") and not utterance.rstrip().endswith("?"):
        return Check(False, "not_a_question")
    if len(leaked_points(utterance, expected_points, answer_text)) >= 2:
        return Check(False, "leaks_expected_points")
    return Check(True)
