"""Doubles for the S3 gateway acceptance tests: an in-process WebSocket, a scripted voice, a stub LLM."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

from app.engine.models import TurnJudgment
from app.gateway.adapters import RealClock, SttAdapter
from app.gateway.backends import MemoryBackend
from app.gateway.protocol import mint_token
from app.gateway.ws import GatewayDeps
from app.engine.ports import InterviewConfig, Question
from app.voice.stt_session import Final, SpeechStart

SECRET = b"g" * 32
SID = "11111111-2222-3333-4444-555555555555"
SPEED = 200.0   # clock compression: a 20 s virtual silence nudge is 0.1 s real

Q_A = Question("qa", "a", "Tell me about caching.", ("p1", "p2"))
Q_B = Question("qb", "b", "Tell me about load balancing.", ("p3", "p4"))
CONFIG = InterviewConfig(duration_s=1500.0, weights={"a": 0.5, "b": 0.5}, questions=(Q_A, Q_B))
ANSWER = "I cache hot keys in redis with a ttl and explicit invalidation on writes"


class FakeWebSocket:
    """Quacks like the Starlette WebSocket the gateway uses. All methods run on the test's loop."""

    def __init__(self, backend_deps: GatewayDeps | None, token: str | None = None, sid: str = SID):
        self.app = SimpleNamespace(state=SimpleNamespace(**({"gateway": backend_deps} if backend_deps else {})))
        self.query_params = {} if token is None else {"ticket": token}
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: list[tuple[str, Any]] = []
        self.closed: tuple[int, str] | None = None
        self.block_sends = False
        self.slow_types: set[str] = set()      # JSON message types whose send takes 0.2 s (cancel-mid-send tests)
        self._changed = asyncio.Event()

    # --- server side API --------------------------------------------------------------------
    async def accept(self): pass

    async def receive(self):
        return await self.incoming.get()

    async def _send(self, kind: str, data: Any):
        while self.block_sends:
            await asyncio.sleep(0.005)
        if kind == "json" and data.get("type") in self.slow_types:
            await asyncio.sleep(0.2)
        self.sent.append((kind, data))
        self._changed.set()

    async def send_bytes(self, b: bytes): await self._send("bytes", b)
    async def send_json(self, d: dict): await self._send("json", json.loads(json.dumps(d)))

    async def close(self, code: int = 1000, reason: str = ""):
        if len(reason.encode()) > 123:                 # a real server refuses such a close frame (RFC 6455)
            raise ValueError("close reason too long")
        if self.closed is None:
            self.closed = (code, reason)
        self.incoming.put_nowait({"type": "websocket.disconnect", "code": code})
        self._changed.set()

    # --- client side helpers ----------------------------------------------------------------
    def say(self, obj: dict): self.incoming.put_nowait({"type": "websocket.receive", "text": json.dumps(obj)})
    def say_raw(self, text: str): self.incoming.put_nowait({"type": "websocket.receive", "text": text})
    def audio(self, b: bytes = b"\x01\x00" * 160): self.incoming.put_nowait({"type": "websocket.receive", "bytes": b})
    def hello(self, after: int = 0): self.say({"type": "hello", "resume_after_seq": after, "sample_rate": 16000})
    def leave(self): self.incoming.put_nowait({"type": "websocket.disconnect", "code": 1001})

    def json_msgs(self) -> list[dict]:
        return [d for k, d in self.sent if k == "json"]

    def events(self) -> list[dict]:
        out = []
        for m in self.json_msgs():
            if m["type"] == "event":
                out.append(m["event"])
            elif m["type"] == "replay":
                out.extend(m["events"])
        return out

    def event_types(self) -> list[str]:
        return [e["type"] for e in self.events()]

    async def wait_for(self, pred, timeout: float = 5.0):
        async def _w():
            while not pred():
                self._changed.clear()
                if pred():
                    return
                await self._changed.wait()
        await asyncio.wait_for(_w(), timeout)

    async def wait_event(self, type_: str, n: int = 1, timeout: float = 5.0):
        await self.wait_for(lambda: self.event_types().count(type_) >= n, timeout)


async def wait_until(pred, timeout: float = 5.0):
    async def _w():
        while not pred():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(_w(), timeout)


# ------------------------------------------------------------------------------ voice
class FakeSttSession:
    """Stands in for SttSession: every fed chunk releases the next scripted answer (speech_start + final)."""

    def __init__(self, answers: list[str]):
        self.answers = list(answers)
        self.fed = 0
        self.commits = 0
        self.closed = False
        self._q: asyncio.Queue = asyncio.Queue()
        self._audio_ms = 0.0

    async def start(self): pass
    async def commit(self): self.commits += 1

    async def feed(self, pcm: bytes):
        self.fed += len(pcm)
        if self.answers:
            text = self.answers.pop(0)
            self._audio_ms += 1000
            self._q.put_nowait(SpeechStart(at_ms=self._audio_ms, arrived_at=0.0))
            self._q.put_nowait(Final(text=text, audio_ms=800, cut_reason=None, arrived_at=0.0,
                                     audio_end_ms=self._audio_ms + 800))

    async def close(self):
        self.closed = True
        self._q.put_nowait(None)

    def __aiter__(self): return self

    async def __anext__(self):
        item = await self._q.get()
        if item is None:
            raise StopAsyncIteration
        return item


class _Handle:
    def __init__(self, sink, durations):
        self.sink, self.durations_ms, self.total_ms, self.cancelled = sink, durations, 30, False

    def cancel(self):
        self.cancelled = True
        self.sink.on_flush()


class FakeTts:
    def __init__(self):
        self.sink = None
        self.spoken: list[list[str]] = []

    async def speak(self, sentences):
        self.spoken.append(list(sentences))
        for _ in sentences:
            self.sink.on_audio(b"\x02\x00" * 320)
        return _Handle(self.sink, [200] * len(sentences))


class FakeVoice:
    def __init__(self, answers):
        self.session = FakeSttSession(answers)
        self.stt = SttAdapter(self.session, RealClock(SPEED))
        self.tts = FakeTts()
        self.closed = False

    async def start(self, sink):
        self.tts.sink = sink
        await self.stt.start()

    async def feed(self, pcm): await self.stt.feed(pcm)

    async def aclose(self):
        self.closed = True
        await self.stt.aclose()


def judgment(points=("p1", "p2")) -> TurnJudgment:
    return TurnJudgment(
        answer_summary="s", on_topic=True, addressed_points=list(points), depth=5,
        candidate_asked_clarification=False, candidate_asked_repeat=False, injection_suspected=False,
        recommended_action="next_question", probe_target=None, utterance="Okay.")


class StubLlm:
    async def judge(self, req, *, timeout_ms: float):
        return judgment(req.expected_points)


def make_deps(**kw) -> GatewayDeps:
    backend = kw.pop("backend", None) or MemoryBackend(CONFIG)
    scripts = kw.pop("scripts", [[ANSWER, ANSWER]])    # one answer script per connection (voice)
    voices: list[FakeVoice] = []

    def factory(_sid):
        v = FakeVoice(scripts[len(voices)] if len(voices) < len(scripts) else [])
        voices.append(v)
        return v

    kw.setdefault("voice_factory", factory)
    llm = kw.pop("llm", None) or StubLlm()
    opts = dict(lease_renew_s=0.02, lease_ttl_s=15.0, idle_timeout_s=30.0, handshake_timeout_s=2.0,
                teardown_timeout_s=2.0)
    opts.update(kw)
    deps = GatewayDeps(backend=backend, llm=llm, secret=SECRET, clock_factory=lambda: RealClock(SPEED), **opts)
    deps.voices = voices  # type: ignore[attr-defined]
    return deps


def token(sid: str = SID, ttl: float = 60.0, now: float | None = None) -> str:
    return mint_token(SECRET, sid, ttl_s=ttl, now=now)


async def assert_no_leaks() -> None:
    await asyncio.sleep(0)
    left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert not left, f"leaked tasks: {[t.get_name() for t in left]}"
