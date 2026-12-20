"""What the candidate actually HEARD after an interrupt.

The LLM context must contain `spoken_text`, not the planned utterance, otherwise the agent
assumes the candidate heard a sentence they talked over.

PITFALL: chars-per-ms is not uniform in speech (numbers, long words, pauses), so the cut
inside the interrupted sentence is an estimate. It only needs to be good to about a
clause, and rounding back to a word boundary keeps it conservative. Evaluation never
scores agent speech, so the error cannot affect a score.
"""
from __future__ import annotations

MARK = "—[interrupted]"


def spoken_text(sentences: list[str], durations_ms: list[int], played_ms: int) -> str:
    if len(sentences) != len(durations_ms):
        raise ValueError("sentences and durations_ms must align")
    out: list[str] = []
    acc = 0
    for s, d in zip(sentences, durations_ms):
        if played_ms >= acc + d:
            out.append(s)
            acc += d
            continue
        remaining = played_ms - acc
        if remaining > 0 and d > 0:
            cut = int(len(s) * remaining / d)
            partial = s[:cut]
            mid_word = 0 < cut < len(s) and not s[cut - 1].isspace() and not s[cut].isspace()
            if mid_word:
                idx = partial.rfind(" ")
                partial = partial[:idx] if idx >= 0 else ""
            partial = partial.rstrip()
            if partial:
                out.append(partial)
        return (" ".join(out) + " " + MARK) if out else MARK
    return " ".join(out)  # fully played: no marker
