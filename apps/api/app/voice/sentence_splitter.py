"""Sentence splitter for TTS streaming. Hard cap 220 chars (Gnani allows 2048; short
sentences give the first chunk sooner and make interrupts discard less audio)."""
from __future__ import annotations

import re

_ABBREV = ("e.g.", "i.e.", "etc.", "vs.", "dr.", "mr.", "mrs.", "ms.", "st.", "no.")
_BOUNDARY = re.compile(r"(?<=[.?!])\s+")


def _split_long(piece: str, max_chars: int) -> list[str]:
    out: list[str] = []
    while len(piece) > max_chars:
        window = piece[: max_chars + 1]
        cut = max(window.rfind(", "), window.rfind("; "), window.rfind(": "))
        if cut < max_chars // 3:  # no good punctuation break: break on a space
            cut = window.rfind(" ")
        if cut <= 0:  # one giant token: hard cut
            cut = max_chars
        else:
            cut += 1
        out.append(piece[:cut].strip())
        piece = piece[cut:].strip()
    if piece:
        out.append(piece)
    return out


def split_sentences(text: str, max_chars: int = 220) -> list[str]:
    text = " ".join(text.split())
    if not text:
        return []
    raw = _BOUNDARY.split(text)
    merged: list[str] = []
    for part in raw:
        if merged and (
            merged[-1].lower().endswith(_ABBREV) or (part[:1].islower() and not merged[-1].endswith(("?", "!")))
        ):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    out: list[str] = []
    for m in merged:
        out.extend(_split_long(m, max_chars) if len(m) > max_chars else [m])
    return [s for s in out if s]
