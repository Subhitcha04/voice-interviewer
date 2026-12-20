"""Diagnostic: ask Gnani TTS to speak sentences, WITHOUT the browser or the gateway, and save what it sends as a WAV.

If the saved WAV already starts mid-sentence, the loss is at the provider / GnaniTTS, not in the web page.
Reads GNANI_API_KEY from the environment (never printed). Writes WAVs next to where you run it (default: tts_listen_N.wav).

    .\\.venv\\Scripts\\python.exe -m scripts.tts_listen
    .\\.venv\\Scripts\\python.exe -m scripts.tts_listen --text "Your own sentence here."
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import wave

from app.config import settings
from app.voice.gnani import GnaniTTS

SAMPLES = [
    "Can you tell me how you would design a system that has to handle a million users?",
    "Thank you. That's the end of the interview; the hiring team will be in touch.",
    "Tell me about a time you debugged a hard problem in production.",
]


def save_wav(path: str, pcm: bytes, rate: int = 16000) -> None:
    with wave.open(path, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", action="append", help="sentence to speak (repeatable); default: three samples")
    args = ap.parse_args()
    key = os.environ.get("GNANI_API_KEY") or sys.exit("GNANI_API_KEY is not set")
    texts = args.text or SAMPLES
    tts = GnaniTTS(key, voice=settings.gnani_voice, url=settings.gnani_tts_url)
    await tts.open()
    try:
        for i, text in enumerate(texts, 1):
            chunk_ms: list[float] = []
            pcm = bytearray()

            def on_chunk(b: bytes) -> None:
                pcm.extend(b); chunk_ms.append(len(b) / 2 / 16000 * 1000)

            res = await tts.synth(text, on_chunk=on_chunk)
            same = bytes(pcm) == res.pcm
            total_ms = len(res.pcm) / 2 / 16000 * 1000
            path = f"tts_listen_{i}.wav"
            save_wav(path, res.pcm)
            print(f"[{i}] {len(text)} chars -> {total_ms:.0f} ms of audio in {len(chunk_ms)} chunks "
                  f"({len(text) / (total_ms / 1000):.1f} chars/s); first chunk at {res.first_chunk_ms:.0f} ms; chunks == result: {same}")
            print(f"    chunk lengths (ms): {[round(c) for c in chunk_ms[:12]]}{' ...' if len(chunk_ms) > 12 else ''}")
            print(f"    saved {path}")
    finally:
        await tts.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
