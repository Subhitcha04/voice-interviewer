"""Deterministic backstop for `addressed_points`.

The real S5 run (owner's Groq key, gpt-oss-20b) returned `addressed_points: []` for ALL ten judged answers, so coverage
stayed 0.0 and the interview could neither stop probing a covered point nor reach rule R4. Code must not depend on a
small LLM to notice that the candidate said "idempotency". This module looks for each expected point's content words
in the answer (4-letter stems, so "idempotent" matches "idempotency" and "scaling" matches "scale") and the runner
UNIONS the hits into the LLM's list. It can only ADD covered points, never remove one the LLM found.

Limits, stated: it is lexical, so a paraphrase with no shared stem is missed (the LLM still gets a vote), and a
candidate who only name-drops a word is counted as covering it. Coverage steers the interview flow only; the SCORE
comes from verified quotes in the evaluation pipeline, so name-dropping cannot buy a score.
"""
from __future__ import annotations

import re

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"the", "and", "for", "with", "that", "this", "from", "into", "when", "your", "are", "use", "using",
                   "how", "why", "what", "can", "does", "not", "any", "all", "its", "per", "via", "vs"})
STEM = 4


def _stems(text: str) -> set[str]:
    return {w[:STEM] for w in _WORD.findall(text.lower().replace("-", "")) if len(w) >= 3 and w not in _STOP}


def lexical_points(answer: str, expected: tuple[str, ...]) -> list[str]:
    """Expected points whose every content word has a stem match in the answer, in the order given."""
    have = _stems(answer)
    out = []
    for p in expected:
        need = _stems(p)
        if need and need <= have:
            out.append(p)
    return out


def merge_addressed(llm_points: list[str], answer: str, expected: tuple[str, ...]) -> list[str]:
    seen = {p.lower() for p in llm_points}
    return list(llm_points) + [p for p in lexical_points(answer, expected) if p.lower() not in seen]
