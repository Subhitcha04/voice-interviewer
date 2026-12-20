"""WS /ws/sessions/{id}?ticket=...  (contract: docs/PROTOCOL.md)

One `Connection` OWNS every task it starts (receiver, feeder, sender, lease renewer, idle watchdog,
runner, kick waiter) and cancels + awaits all of them in `_cleanup`, so nothing leaks.

Who decides what: the InterviewRunner (code) decides every interview action. The gateway only moves
bytes and persisted events, enforces the lease, and maps connection loss onto runner pause/resume.
Client `barge_in` is advisory telemetry; it never cancels or chooses anything.
"""
from __future__ import annotations

import asyncio
import logging
import time
from uuid import UUID

from typing import Any

from fastapi import APIRouter, WebSocket

from app.engine.runner import InterviewRunner, State
from app.persistence.event_store import StaleLease
from app.gateway.adapters import Voice
from app.gateway.deps import GatewayDeps, _BroadcastStore, _Sink, _wire
from app.gateway.outbox import Outbox
from app.observability import METRICS
from app.gateway.protocol import (
    CLOSE_AUTH, CLOSE_HANDSHAKE, CLOSE_IDLE, CLOSE_LEASE_LOST, CLOSE_MALFORMED, CLOSE_NORMAL,
    CLOSE_SLOW, CLOSE_UNAVAILABLE, SAMPLE_RATE, BargeIn, Heartbeat, Hello, PlaybackPosition,
    ProtocolError, TokenError, check_audio_frame, parse_client_message, verify_token,
)

log = logging.getLogger("gateway")
router = APIRouter()

class Connection:
    def __init__(self, ws: WebSocket, sid: str, deps: GatewayDeps, prev: "Connection | None" = None):
        self.ws, self.sid, self.d, self._prev = ws, sid, deps, prev
        self._inflight: Any = None
        self._store: _BroadcastStore | None = None
        self.outbox = Outbox(max_bytes=deps.outbox_max_bytes, max_items=deps.outbox_max_items,
                             max_captions=deps.outbox_max_captions)
        self.sink = _Sink(self.outbox)
        self.done = asyncio.Event()
        self.kicked = asyncio.Event()
        self.last_rx = time.monotonic()
        self.audio_bytes_in = 0
        self.client_played_ms = 0          # advisory, clamped telemetry from the client
        self.client_barge_ins = 0
        self._inbound: asyncio.Queue[bytes] = asyncio.Queue(maxsize=deps.inbound_max_frames)
        self._tasks: list[asyncio.Task] = []
        self._voice: Voice | None = None
        self._epoch: int | None = None
        self._runner: InterviewRunner | None = None
        self._runner_task: asyncio.Task | None = None

    # ---- called by a newer connection for the same session ---------------------------------
    async def kick(self) -> None:
        self.kicked.set()
        try:
            await asyncio.wait_for(self.done.wait(), self.d.teardown_timeout_s + 2)
        except asyncio.TimeoutError:
            log.warning("kick: previous connection did not finish in time")

    # ---- lifecycle ---------------------------------------------------------------------------
    async def run(self) -> None:
        close_code, reason = CLOSE_NORMAL, "bye"
        METRICS.gauge_add("vi_ws_connections", 1)
        try:
            close_code, reason = await self._serve()
        except asyncio.CancelledError:
            close_code, reason = 1012, "shutdown"
            raise
        except Exception as e:  # never leak details (could contain transcript text)
            log.error("gateway session error: %s", type(e).__name__)
            close_code, reason = 1011, "internal error"
        finally:
            METRICS.gauge_add("vi_ws_connections", -1)
            METRICS.inc("vi_ws_close_total", code=str(close_code))
            await self._cleanup()
            await self._drain_control()
            try:
                reason = reason.encode()[:100].decode(errors="ignore")   # RFC 6455: close reason <= 123 bytes
                await asyncio.wait_for(self.ws.close(code=close_code, reason=reason), 2.0)
            except Exception:
                pass
            self.done.set()

    async def _serve(self) -> tuple[int, str]:
        d = self.d
        kick_task = self._spawn(self.kicked.wait(), "kick")
        hello_task = self._spawn(self._read_hello(), "hello")
        await asyncio.wait({kick_task, hello_task}, timeout=d.handshake_timeout_s, return_when=asyncio.FIRST_COMPLETED)
        if self.kicked.is_set():
            self.outbox.put_control({"type": "session_taken_over"})
            return CLOSE_LEASE_LOST, "taken over"
        if not hello_task.done():
            return CLOSE_HANDSHAKE, "no hello"
        try:
            hello: Hello = hello_task.result()
        except ProtocolError as e:
            return CLOSE_MALFORMED, str(e)
        except EOFError:
            return CLOSE_NORMAL, "client left"

        if self._prev is not None:                      # newest connection wins: stop the old one cleanly first
            await self._prev.kick()
            if self.kicked.is_set():                    # ...unless a newer one already kicked US meanwhile
                self.outbox.put_control({"type": "session_taken_over"})
                return CLOSE_LEASE_LOST, "taken over"
        self._epoch = await d.backend.acquire(self.sid, d.owner, d.lease_ttl_s)
        if self._epoch is None:
            METRICS.inc("vi_lease_denied_total")
            return CLOSE_LEASE_LOST, "lease held elsewhere"
        epoch = self._epoch
        store = d.backend.store(self.sid, epoch)
        config = await d.backend.load_config(self.sid)
        resume = await d.backend.load_resume(self.sid)

        self._spawn(self._sender(), "sender")
        self.outbox.put_control({"type": "ready", "session_id": self.sid, "lease_epoch": epoch,
                                 "resumed": resume is not None, "sample_rate": SAMPLE_RATE,
                                 "duration_s": config.duration_s,
                                 "time_used_ms": resume.time_used_ms if resume is not None else 0})
        after = hello.resume_after_seq
        while batch := await store.events_after(after):
            wire = [_wire(self.sid, e["seq"], e["type"], e["payload"], e["generation_epoch"]) for e in batch]
            for i in range(0, len(wire), 100):          # bounded message size; each counts against the outbox
                self.outbox.put_control({"type": "replay", "events": wire[i:i + 100]})
            after = batch[-1]["seq"]
        if resume is not None and resume.state == State.COMPLETED.value:
            self.outbox.put_control({"type": "session_completed", "reason": "already_completed"})
            await d.backend.release(self.sid, d.owner, epoch)
            return CLOSE_NORMAL, "completed"

        bstore = _BroadcastStore(store, self.outbox, self.sink, self.sid)
        self._store = bstore
        self._voice = d.voice_factory(self.sid)
        await self._voice.start(self.sink)
        if resume is not None:
            METRICS.inc("vi_session_resumes_total")
        if resume is not None and resume.state == State.PAUSED.value:
            await bstore.append(type="SESSION_RESUMED", generation_epoch=resume.generation_epoch,
                                payload={"resume_state": resume.state, "replay_from_seq": hello.resume_after_seq})
        self._runner = InterviewRunner(config, stt=self._voice.stt, tts=self._voice.tts, llm=d.llm,
                                       store=bstore, clock=d.clock_factory(), resume=resume)
        self._runner_task = self._spawn(self._runner.run(), "runner")
        watch = {
            "recv": self._spawn(self._receiver(), "recv"),
            "feed": self._spawn(self._feeder(), "feed"),
            "renew": self._spawn(self._renewer(epoch), "renew"),
            "idle": self._spawn(self._watchdog(), "idle"),
            "slow": self._spawn(self.outbox.overflow_event.wait(), "slow"),
            "runner": self._runner_task, "kick": kick_task,
        }
        await asyncio.wait(watch.values(), return_when=asyncio.FIRST_COMPLETED)
        return await self._finish(watch, epoch)

    async def _finish(self, watch: dict[str, asyncio.Task], epoch: int) -> tuple[int, str]:
        d, runner, rt = self.d, self._runner, self._runner_task
        assert runner is not None and rt is not None and self._voice is not None
        done = {k for k, t in watch.items() if t.done()}
        # a task that ended abnormally is a failure of its own kind
        failed = [k for k in done - {"runner", "kick"} if watch[k].exception() is not None
                  and not isinstance(watch[k].exception(), asyncio.CancelledError)]
        if "runner" in done and rt.exception() is None and runner.state.value == State.COMPLETED.value:
            self.outbox.put_control({"type": "session_completed", "reason": "completed"})
            await d.backend.release(self.sid, d.owner, epoch)
            METRICS.inc("vi_sessions_completed_total")
            if d.on_completed is not None:                # evaluation is enqueued here; the worker's sweeper catches a missed one
                try:
                    await d.on_completed(self.sid)
                except Exception as e:  # noqa: BLE001
                    log.error("on_completed hook failed: %s", type(e).__name__)
            return CLOSE_NORMAL, "completed"
        lease_lost = "renew" in done and watch["renew"].exception() is None
        if lease_lost or runner.stopped_reason == "stale_lease":
            await self._stop_runner(cancel=True)          # fenced: write nothing more
            return CLOSE_LEASE_LOST, "lease lost"
        # Everything else is a lost connection (or provider/kick): let the runner PERSIST the pause.
        if "runner" not in done:
            self._voice.stt.fail()
            await self._stop_runner(cancel=False)
            await self._ensure_paused()
        if "kick" in done:
            self.outbox.put_control({"type": "session_taken_over"})
            return CLOSE_LEASE_LOST, "taken over"
        if runner.stopped_reason == "stale_lease":
            return CLOSE_LEASE_LOST, "lease lost"
        # The pause is durable now, so RELEASE the lease instead of holding it: a reconnect can land on ANY pod (load
        # balancer, redeploy) and must not wait out a hold window for a pod that may no longer exist. Safety does not need
        # the hold: the fencing epoch already stops a zombie writer. (A killed pod cannot release; its lease expires in
        # lease_ttl_s, and the client's reconnect schedule (~70 s) outlasts that.)
        try:
            await d.backend.release(self.sid, d.owner, epoch)
        except Exception:
            pass
        if "idle" in done:
            return CLOSE_IDLE, "idle"
        if "slow" in done:
            return CLOSE_SLOW, "client too slow"
        if "recv" in done and isinstance(watch["recv"].exception(), ProtocolError):
            return CLOSE_MALFORMED, str(watch["recv"].exception())
        provider_down = "runner" in done and rt.exception() is None and runner.state.value == State.PAUSED.value
        if provider_down or failed or ("runner" in done and rt.exception() is not None):
            self.outbox.put_control({"type": "error", "code": "internal", "message": "interview engine failed"})
            return 1011, "internal error"
        return CLOSE_NORMAL, "client left"

    async def _ensure_paused(self) -> None:
        """The runner only notices a lost STT at its next `next_within`; mid-LLM-call or mid-TTS it may
        not get there before teardown. Then WE persist the pause through the same fenced store, so
        resume works (Scenario D). Skipped when the runner already paused/completed or was fenced."""
        r, store = self._runner, self._store
        if r is None or store is None or r.stopped_reason == "stale_lease":
            return
        if r.state in (State.PAUSED, State.COMPLETED):
            return
        snap = r.snapshot()
        try:
            await store.append(type="CONNECTION_LOST", payload={"last_frame_at": 0},
                               generation_epoch=snap.generation_epoch + 1)
            await store.append(type="SESSION_PAUSED", generation_epoch=snap.generation_epoch + 1,
                               payload={"reason": "connection", "clock_paused_at": snap.time_used_ms,
                                        "resume_state": snap.state},
                               state_update={"state": State.PAUSED.value,
                                             "generation_epoch": snap.generation_epoch + 1})
        except StaleLease:
            r.stopped_reason = "stale_lease"

    async def _stop_runner(self, *, cancel: bool) -> None:
        rt = self._runner_task
        if rt is None or rt.done():
            return
        if not cancel:
            try:
                await asyncio.wait_for(asyncio.shield(rt), self.d.teardown_timeout_s)
                return
            except (asyncio.TimeoutError, Exception):
                pass
        rt.cancel()
        try:
            await rt
        except (asyncio.CancelledError, Exception):
            pass

    # ---- tasks ---------------------------------------------------------------------------------
    def _spawn(self, coro, name: str) -> asyncio.Task:
        t = asyncio.create_task(coro, name=f"gw-{name}")
        self._tasks.append(t)
        return t

    async def _cleanup(self) -> None:
        for t in self._tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._voice is not None:
            try:
                await asyncio.wait_for(self._voice.aclose(), self.d.teardown_timeout_s)
            except Exception:
                log.warning("voice close failed or timed out")

    async def _drain_control(self) -> None:
        """Best effort: flush the final control messages (completed / taken_over / error) before close.
        A message the cancelled sender was in the middle of is re-sent first (a duplicate is harmless:
        events are deduped by seq, the terminal messages are idempotent)."""
        pending = self._inflight
        self._inflight = None
        while pending is not None or (pending := self.outbox.pop_nowait()) is not None:
            it, pending = pending, None
            if it.kind == "audio":
                continue
            try:
                await asyncio.wait_for(self.ws.send_json(it.data), 1.0)
            except Exception:
                return

    async def _read_hello(self) -> Hello:
        msg = await self._recv_message()
        if not isinstance(msg, Hello):
            raise ProtocolError("first message must be hello")
        return msg

    async def _recv_message(self):
        """Next validated client message; raises ProtocolError on bad input, EOFError on disconnect."""
        m = await self.ws.receive()
        self.last_rx = time.monotonic()
        if m["type"] == "websocket.disconnect":
            raise EOFError
        if m.get("bytes") is not None:
            raise ProtocolError("binary audio before hello")
        if m.get("text") is None:
            raise ProtocolError("empty frame")
        return parse_client_message(m["text"])

    async def _receiver(self) -> None:
        while True:
            m = await self.ws.receive()
            self.last_rx = time.monotonic()
            if m["type"] == "websocket.disconnect":
                return
            if m.get("bytes") is not None:
                check_audio_frame(m["bytes"])
                try:
                    self._inbound.put_nowait(m["bytes"])
                except asyncio.QueueFull:
                    self.outbox.overflow_event.set()      # we can not keep up with this client: CLOSE_SLOW
                    return
                self.audio_bytes_in += len(m["bytes"])
                continue
            if m.get("text") is None:
                raise ProtocolError("empty frame")
            msg = parse_client_message(m["text"])
            if isinstance(msg, Heartbeat):
                self.outbox.put_control({"type": "heartbeat_ack", "client_ts": msg.client_ts,
                                         "server_ts": self.d.now()})
            elif isinstance(msg, BargeIn):
                self.client_barge_ins += 1
                self.client_played_ms = msg.played_ms
            elif isinstance(msg, PlaybackPosition):
                self.client_played_ms = msg.played_ms
            else:
                raise ProtocolError("duplicate hello")

    async def _feeder(self) -> None:
        assert self._voice is not None
        while True:
            await self._voice.feed(await self._inbound.get())

    async def _sender(self) -> None:
        while True:
            it = await self.outbox.pop()
            self._inflight = it if it.kind != "audio" else None   # a cancel mid-send must not lose control msgs
            if it.kind == "audio":
                await self.ws.send_bytes(it.data)
            else:
                await self.ws.send_json(it.data)
            self._inflight = None

    async def _renewer(self, epoch: int) -> None:
        while True:
            await asyncio.sleep(self.d.lease_renew_s)
            try:
                if not await self.d.backend.renew(self.sid, self.d.owner, epoch, self.d.lease_ttl_s):
                    return
            except Exception:       # a DB blip is not a lost lease; the next renew (or the epoch fence) decides
                log.warning("lease renew failed transiently")

    async def _watchdog(self) -> None:
        idle = self.d.idle_timeout_s
        while time.monotonic() - self.last_rx < idle:
            await asyncio.sleep(max(0.01, min(1.0, idle / 4)))


@router.websocket("/ws/sessions/{session_id}")
async def ws_session(ws: WebSocket, session_id: str) -> None:
    deps: GatewayDeps | None = getattr(ws.app.state, "gateway", None)
    await ws.accept()
    if deps is None:
        await ws.close(code=CLOSE_UNAVAILABLE, reason="gateway not configured")
        return
    try:
        UUID(session_id)
        verify_token(deps.secret, ws.query_params.get("ticket", ""), session_id, now=deps.now())
    except (ValueError, TokenError):
        await ws.close(code=CLOSE_AUTH, reason="unauthorized")
        return
    conn = Connection(ws, session_id, deps, prev=deps.registry.get(session_id))
    deps.registry[session_id] = conn       # synchronous with the lookup: two racing connects can't both win
    try:
        await conn.run()
    finally:
        if deps.registry.get(session_id) is conn:
            del deps.registry[session_id]
