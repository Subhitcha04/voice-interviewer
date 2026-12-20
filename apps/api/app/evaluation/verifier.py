"""Evidence Verifier: a quote is evidence only if CODE finds it in the stored transcript.

Matching is token-based, not substring-based, so that:
  * punctuation, case and fillers (um/uh/erm) never cause a false reject;
  * char offsets still point into the ORIGINAL segment text (each token remembers where
    it came from), which is what the UI highlights;
  * a quote that spans a VAD boundary (two adjacent segments) still verifies.

PITFALL (the one that bites first): do NOT normalise by deleting characters and then
searching the shortened string. You lose the mapping back to the original text and the
highlight lands in the wrong place. Tokens with offsets avoid that.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

FILLERS = {"um", "umm", "uh", "uhh", "erm", "er", "hmm"}
_TOKEN = re.compile(r"[\w']+")
MIN_QUOTE_TOKENS = 5
MAX_QUOTE_TOKENS = 60


@dataclass(frozen=True)
class Segment:
    id: str
    text: str
    start_ms: int
    end_ms: int
    quality_issue: bool = False  # audio_quality_issue flag from the Turn Manager


@dataclass(frozen=True)
class Span:
    segment_id: str          # segment where the quote starts
    end_segment_id: str      # segment where it ends (same unless it crosses a boundary)
    char_start: int          # offset in segment_id's text
    char_end: int            # offset in end_segment_id's text
    approx_start_ms: int     # interpolated inside the segment; APPROXIMATE, label it so in the UI


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str = "verified"
    span: Span | None = None
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Tok:
    norm: str
    seg: int
    start: int
    end: int


def _norm(raw: str) -> str:
    return raw.lower().replace("'", "").replace("_", "")


def _tokens(text: str, seg_index: int) -> list[_Tok]:
    out = []
    for m in _TOKEN.finditer(text):
        n = _norm(m.group())
        if n and n not in FILLERS:
            out.append(_Tok(n, seg_index, m.start(), m.end()))
    return out


def _quote_tokens(quote: str) -> list[str]:
    return [t.norm for t in _tokens(quote, -1)]


def verify_quote(
    quote: str,
    cited_segment_id: str,
    thread: list[Segment],
    *,
    polarity: str = "positive",
) -> Verdict:
    """`thread` = ordered candidate segments of one question thread."""
    ids = [s.id for s in thread]
    if cited_segment_id not in ids:
        return Verdict(False, "unknown_segment")
    ci = ids.index(cited_segment_id)

    q = _quote_tokens(quote)
    if not (MIN_QUOTE_TOKENS <= len(q) <= MAX_QUOTE_TOKENS):
        return Verdict(False, "quote_length")

    stream: list[_Tok] = []
    for i, seg in enumerate(thread):
        stream.extend(_tokens(seg.text, i))

    n = len(q)
    best: tuple[int, int] | None = None  # (start index in stream, priority)
    for i in range(0, len(stream) - n + 1):
        if all(stream[i + k].norm == q[k] for k in range(n)):
            segs = {stream[i + k].seg for k in range(n)}
            if ci in segs:
                best = (i, 0)
                break
            if segs & {ci - 1, ci + 1} and best is None:
                best = (i, 1)  # adjacent segment: tolerated, keep scanning for an exact one
    if best is None:
        return Verdict(False, "not_found")

    i, prio = best
    first, last = stream[i], stream[i + n - 1]
    seg0 = thread[first.seg]
    notes = ["found_in_adjacent_segment"] if prio == 1 else []

    # Fairness rule: STT-damaged audio can never be NEGATIVE evidence.
    touched = {stream[i + k].seg for k in range(n)}
    if polarity == "negative" and any(thread[t].quality_issue for t in touched):
        return Verdict(False, "negative_on_low_quality_audio")

    dur = max(0, seg0.end_ms - seg0.start_ms)
    frac = first.start / max(1, len(seg0.text))
    approx = seg0.start_ms + int(frac * dur)
    span = Span(seg0.id, thread[last.seg].id, first.start, last.end, approx)
    return Verdict(True, "verified", span, notes)
