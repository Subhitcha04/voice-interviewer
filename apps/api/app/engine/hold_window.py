"""Adaptive end-of-turn hold window (Scenario A/C).

Gnani gives FINAL transcripts only, one per VAD segment. A segment ending is NOT the
answer ending, so after each segment we wait `hold_window_ms(answer_so_far)` for a new
`speech_start`. If none arrives the answer is committed.

Rule order (first match wins). The owner asked for much longer waits after the S5 GATE run ("it takes 1 second
pause as the student done"; a filler like "ahh" means they are thinking, not done), so the blueprint's 600 ms is gone:
  1. "I think..." / "let me think" without terminal punctuation  -> 30 s  (thinking)
  2. last word is a hesitation sound ("um", "uh", "ahh", "hmm")   -> 30 s  (thinking)
  3. last word is a connective ("so", "and", "because", ...)       -> 4 s   (mid-thought, not thinking)
  4. fewer than 8 words in the whole answer so far                 -> 3 s
  5. ends with . ? ! (not an ellipsis)                             -> 1.5 s
  6. anything else (no terminal punctuation)                       -> 2.5 s

Only a TRAILING hesitation counts: an "um" in the middle of a finished answer must not cost 30 s. Rules 2 and 3 ignore
punctuation on purpose, because STT may emit "Um." as a sentence. The cost is that an answer ending "...works well."
waits 4 s: a latency cost, never a correctness bug. These numbers are the owner's call and are UNTUNED: tune with a
human voice (they trade answer-cutting against dead air; the blueprint NFR-1 first-audio target is now missed by design).
"""
from __future__ import annotations

import re
from typing import NamedTuple

THINKING_HOLD_MS = 30_000
CONNECTIVE_HOLD_MS = 4_000
SHORT_ANSWER_HOLD_MS = 3_000
TERMINAL_HOLD_MS = 1_500
NO_TERMINAL_HOLD_MS = 2_500
EMPTY_HOLD_MS = 2_000

# Sounds that mean "I am thinking" (the candidate is not finished).
HESITATION_END = {
    "um", "umm", "uh", "uhh", "uhm", "er", "erm", "hmm", "hm", "mm", "mmm",
    "ah", "ahh", "aah", "eh", "ehh", "oh", "ohh",
}
# Words that mean "I am about to continue" (mid-thought, but not a pause to think).
CONNECTIVE_END = {"so", "and", "because", "like", "but", "or", "then", "well", "also", "plus"}
FILLER_END = HESITATION_END | CONNECTIVE_END   # runner.py ignores these when counting barge-in words
# "I think," / "I think..." / "let me think" but NOT "I think." (that is a finished sentence).
_THINKING_RE = re.compile(
    r"(?:\bi think|\blet me think|\blet me see|\bhmm+)(?:\s*(?:…|\.{2,}|,|-|—))?\s*$", re.I
)
_WORD_RE = re.compile(r"[\w']+")


class Hold(NamedTuple):
    ms: int
    rule: str


def _ends_terminal(text: str) -> bool:
    t = text.rstrip()
    if t.endswith("…") or t.endswith(".."):
        return False
    return t.endswith((".", "?", "!"))


def hold_window_ms(answer_text: str) -> Hold:
    text = answer_text.strip()
    words = _WORD_RE.findall(text)
    if not words:
        return Hold(EMPTY_HOLD_MS, "empty")
    if _THINKING_RE.search(text):
        return Hold(THINKING_HOLD_MS, "thinking_phrase")
    last = words[-1].lower()
    if last in HESITATION_END:
        return Hold(THINKING_HOLD_MS, "hesitation_end")
    if last in CONNECTIVE_END:
        return Hold(CONNECTIVE_HOLD_MS, "connective_end")
    if len(words) < 8:
        return Hold(SHORT_ANSWER_HOLD_MS, "short_answer")
    if _ends_terminal(text):
        return Hold(TERMINAL_HOLD_MS, "terminal_punct")
    return Hold(NO_TERMINAL_HOLD_MS, "no_terminal_punct")
