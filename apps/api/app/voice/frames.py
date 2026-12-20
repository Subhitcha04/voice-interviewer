"""Reframer: any-sized PCM in, exact 1,024-byte frames out.

Gnani STT requires EVERY frame to be exactly 1,024 bytes (512 samples @16 kHz = 32 ms,
PROVIDER_FACTS). The capture worklet and the network hand us arbitrary-sized PCM runs, so
we buffer and re-slice. Bytes are never dropped or reordered: the concatenation of every
frame `push` has ever returned, plus `pending`, equals the concatenation of every byte fed.
"""
from __future__ import annotations

from app.voice.gnani import FRAME_BYTES


class Reframer:
    def __init__(self, frame_bytes: int = FRAME_BYTES):
        if frame_bytes <= 0:
            raise ValueError("frame_bytes must be positive")
        self._fb = frame_bytes
        self._buf = bytearray()

    def push(self, pcm: bytes) -> list[bytes]:
        """Append `pcm` and return every complete frame now available, in order.
        The trailing partial frame is carried for the next push."""
        self._buf.extend(pcm)
        fb = self._fb
        n = len(self._buf) // fb
        out = [bytes(self._buf[i * fb : (i + 1) * fb]) for i in range(n)]
        del self._buf[: n * fb]
        return out

    @property
    def pending(self) -> int:
        """Bytes buffered but not yet emitted (always < frame size)."""
        return len(self._buf)

    def flush(self) -> list[bytes]:
        """End of stream: emit the carried remainder as one zero-padded frame, or [] if empty.
        Padding with silence never fabricates words; it only lets the last partial frame be sent."""
        if not self._buf:
            return []
        frame = bytes(self._buf) + b"\x00" * (self._fb - len(self._buf))
        self._buf.clear()
        return [frame]
