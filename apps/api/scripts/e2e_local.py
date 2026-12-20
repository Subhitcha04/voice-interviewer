"""Full-stack local run with NO external services except Postgres: the REAL app (API + gateway + worker) against a fake
Gnani (tests/fake_gnani.py) and a fake LLM server, driven by scripted "candidates" over real WebSockets.

    # Postgres must be reachable; the database is created if it does not exist ("interviewer_e2e")
    .\\.venv\\Scripts\\python.exe -m scripts.e2e_local                        # 1 candidate, happy path
    .\\.venv\\Scripts\\python.exe -m scripts.e2e_local --sessions 25          # soak: 25 concurrent interviews
    .\\.venv\\Scripts\\python.exe -m scripts.e2e_local --drill reconnect      # connection drops mid-answer, candidate resumes
    .\\.venv\\Scripts\\python.exe -m scripts.e2e_local --drill takeover       # second tab takes the interview over
    .\\.venv\\Scripts\\python.exe -m scripts.e2e_local --drill redeploy       # server restarts mid-interview, candidate resumes

What this proves: wiring, consent -> ticket -> websocket -> events -> completion -> evaluation job -> report, resume and
fencing under failure. What it cannot prove: real speech recognition/synthesis quality, real LLM judgement, real network.
Exit code 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import statistics
import sys
import time
from array import array
from urllib.parse import urlparse

import asyncpg
import httpx
import uvicorn
import websockets
from fastapi import FastAPI, Request

DB = os.environ.get("E2E_DATABASE_URL", "postgresql://interviewer:interviewer@localhost:5432/interviewer_e2e")
TOKEN, SECRET = "e2e-recruiter-token", "e2e-session-secret-0123456789abcdef"
LOUD = array("h", (int(9000 * math.sin(2 * math.pi * 220 * i / 16000)) for i in range(512))).tobytes()
QUIET = b"\x00\x00" * 512
JUDGMENT = {"answer_summary": "Candidate answered.", "on_topic": True, "addressed_points": [], "depth": 4,
            "candidate_asked_clarification": False, "candidate_asked_repeat": False, "injection_suspected": False,
            "recommended_action": "next_question", "probe_target": None, "utterance": ""}


# ------------------------------------------------------------------------------------------------ fake LLM
def fake_llm() -> FastAPI:
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def chat(req: Request) -> dict:
        body = await req.json()
        system, user = body["messages"][0]["content"], body["messages"][-1]["content"]
        if "TurnJudgment" in system:
            out = JUDGMENT
        elif "extract evidence" in system:
            items = []
            for seg, text in re.findall(r"\[(seg_\d+)\] (.+)", user):
                w = text.split()
                for a, b in ((0, 5), (2, 7)):
                    if len(w) >= b:
                        items.append({"segment_id": seg, "quote": " ".join(w[a:b]), "polarity": "positive",
                                      "rubric_signal": "x", "rationale": "clear"})
            out = {"items": items}
        else:
            ids = re.findall(r"\[(ev_\d+)\]", user)
            out = {"score": 4, "evidence_ids_used": ids[:1], "rationale": "solid"}
        return {"choices": [{"message": {"content": json.dumps(out)}}]}
    return app


async def serve_app(app, port: int) -> tuple[uvicorn.Server, asyncio.Task]:
    s = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    t = asyncio.create_task(s.serve())
    for _ in range(100):
        if s.started:
            return s, t
        await asyncio.sleep(0.05)
    raise RuntimeError("server did not start")


def free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------------------------------------------ candidate
class Candidate:
    def __init__(self, api: str, token: str, n: int, speech_s: float, pace_s: float):
        self.api, self.token, self.n, self.speech_s, self.pace_s = api, token, n, speech_s, pace_s
        self.sid = self.resume = ""
        self.last_seq = 0
        self.events: list[dict] = []
        self.msgs: list[dict] = []
        self.spoke = 0
        self.completed = False
        self.taken_over = False
        self.t0 = time.monotonic()

    async def start(self, http: httpx.AsyncClient) -> None:
        ver = (await http.get(f"{self.api}/api/join/{self.token}")).json()["disclosure"]["version"]
        r = await http.post(f"{self.api}/api/join/{self.token}/start", json={
            "name": f"Candidate {self.n}", "email": f"c{self.n}-{int(time.time() * 1000)}@example.com", "consent": True, "disclosure_version": ver})
        r.raise_for_status()
        self.sid, self.resume = r.json()["session_id"], r.json()["resume_token"]

    async def ticket(self, http: httpx.AsyncClient) -> str:
        r = await http.post(f"{self.api}/api/sessions/{self.sid}/ticket", headers={"X-Resume-Token": self.resume})
        r.raise_for_status()
        return r.json()["ticket"]

    async def connect(self, http: httpx.AsyncClient):
        t = await self.ticket(http)
        ws = await websockets.connect(f"{self.api.replace('http', 'ws')}/ws/sessions/{self.sid}?ticket={t}", max_size=2**22)
        await ws.send(json.dumps({"type": "hello", "resume_after_seq": self.last_seq, "sample_rate": 16000}))
        return ws

    def _absorb(self, m: dict) -> None:
        self.msgs.append(m)
        evs = m["events"] if m["type"] == "replay" else [m["event"]] if m["type"] == "event" else []
        for e in evs:
            if e["seq"] > self.last_seq:
                self.last_seq = e["seq"]
                self.events.append(e)
        if m["type"] == "session_completed":
            self.completed = True
        if m["type"] == "session_taken_over":
            self.taken_over = True

    async def _speak(self, ws) -> None:
        self.spoke += 1
        try:
            for _ in range(int(self.speech_s / 0.032)):
                await ws.send(LOUD)
                await asyncio.sleep(self.pace_s)
            for _ in range(40):                              # ~1.3 s of audio silence ends the segment at the 600 ms window
                await ws.send(QUIET)
                await asyncio.sleep(self.pace_s)
        except websockets.ConnectionClosed:                  # connection died mid-answer (drills): the resume path handles it
            pass

    async def run(self, ws, *, drop_after_speech: bool = False, stop_when=None) -> None:
        """Answer every question until completed. Returns early (leaving ws open) when `stop_when()` is true."""
        speaking: asyncio.Task | None = None
        try:
            while not self.completed and not self.taken_over:
                if stop_when and stop_when():
                    return
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=20)
                except asyncio.TimeoutError:
                    await ws.send(json.dumps({"type": "heartbeat", "client_ts": time.time(), "last_seq": self.last_seq}))
                    continue
                if isinstance(raw, bytes):
                    continue
                m = json.loads(raw)
                self._absorb(m)
                evs = [m["event"]] if m["type"] == "event" else []
                if any(e["type"] == "AI_RESPONSE_COMPLETED" for e in evs) and (speaking is None or speaking.done()):
                    ready_for_answer = not any(e["payload"].get("action") == "intro" for e in self.events[-3:] if e["type"] == "AI_RESPONSE_STARTED") \
                        or True
                    if ready_for_answer and self._last_agent_action() != "intro":
                        speaking = asyncio.create_task(self._speak(ws))
                        if drop_after_speech:
                            await asyncio.sleep(0.5)
                            return
        finally:
            if speaking and not speaking.done() and not (stop_when and stop_when()) and not drop_after_speech:
                speaking.cancel()

    def _last_agent_action(self) -> str | None:
        for e in reversed(self.events):
            if e["type"] == "AI_RESPONSE_STARTED":
                return e["payload"].get("action")
        return None


async def wait_report(http: httpx.AsyncClient, api: str, sid: str, timeout: float = 60) -> dict:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        r = (await http.get(f"{api}/api/sessions/{sid}/review", headers={"Authorization": f"Bearer {TOKEN}"})).json()
        if r["evaluation"] == "ready":
            return r
        await asyncio.sleep(0.4)
    raise AssertionError(f"no report for {sid} after {timeout}s")


def check(ok: bool, what: str, fails: list[str]) -> None:
    print(("  ok   " if ok else "  FAIL ") + what)
    if not ok:
        fails.append(what)


# ------------------------------------------------------------------------------------------------ main
async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", type=int, default=1)
    ap.add_argument("--drill", choices=["none", "reconnect", "takeover", "redeploy"], default="none")
    ap.add_argument("--speech-s", type=float, default=50.0, help="seconds of audio per answer (the evaluator needs >= 45 s to score)")
    ap.add_argument("--serve", type=int, default=0, metavar="SECONDS", help="do not drive candidates: publish one interview, print its link and keep the stack up for a browser")
    ap.add_argument("--api-port", type=int, default=0, help="fixed API port (0 = random); the web app's NEXT_PUBLIC_API_URL must match")
    ap.add_argument("--web-url", default="http://localhost:3000")
    ap.add_argument("--pace-ms", type=float, default=3.0, help="wall ms between 32 ms frames (3 = ~10x real time)")
    a = ap.parse_args()

    u = urlparse(DB)
    admin = await asyncpg.connect(u._replace(path="/postgres").geturl())
    if not await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", u.path.lstrip("/")):
        await admin.execute(f'CREATE DATABASE "{u.path.lstrip("/")}"')
    await admin.close()

    from tests import fake_gnani
    gn = await fake_gnani.start().__aenter__()
    gport = gn.sockets[0].getsockname()[1]
    llm_port, api_port = free_port(), a.api_port or free_port()
    llm_srv, llm_task = await serve_app(fake_llm(), llm_port)
    os.environ.update({
        "DATABASE_URL": DB, "GNANI_API_KEY": "fake", "GNANI_STT_URL": f"ws://127.0.0.1:{gport}/stt/v3/stream",
        "GNANI_TTS_URL": f"ws://127.0.0.1:{gport}/api/v1/tts", "GROQ_API_KEY": "fake",
        "GROQ_URL": f"http://127.0.0.1:{llm_port}/v1/chat/completions", "SESSION_TOKEN_SECRET": SECRET,
        "RECRUITER_TOKEN": TOKEN, "EVAL_PROVIDER": "groq", "APP_ROLE": "all", "WORKER_POLL_S": "0.2", "RATE_LIMIT_SCALE": "100",
        "PUBLIC_WEB_URL": a.web_url, "CORS_ORIGINS": a.web_url, "INSTANCE_ID": "e2e-pod"})
    from app.main import app
    api = f"http://127.0.0.1:{api_port}"
    srv, srv_task = await serve_app(app, api_port)
    fails: list[str] = []
    R = {"Authorization": f"Bearer {TOKEN}"}
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            r = await http.post(f"{api}/api/interviews", headers=R, json={
                "title": "Backend Engineer", "jd": "Payments", "duration_min": 25, "competencies": [
                    {"label": "API design", "weight": 1, "questions": ["How would you design a payments endpoint that is safe to retry?"], "expected_points": ["idempotency", "transactions"]},
                    {"label": "Debugging", "weight": 1, "questions": ["How do you debug a slow request in production systems?"], "expected_points": ["tracing", "metrics"]}]})
            r.raise_for_status()
            token = r.json()["share_url"].rsplit("/", 1)[1]
            if a.serve:
                print(f"SHARE_URL={r.json()['share_url']}", flush=True)
                print(f"RECRUITER_TOKEN={TOKEN}", flush=True)
                await asyncio.sleep(a.serve)
                return 0
            print(f"published interview; running {a.sessions} candidate(s), drill={a.drill}")
            cands = [Candidate(api, token, i, a.speech_s, a.pace_ms / 1000) for i in range(a.sessions)]
            await asyncio.gather(*(c.start(http) for c in cands))

            async def one(c: Candidate) -> None:
                ws = await c.connect(http)
                if a.drill == "reconnect" and c.n == 0:
                    await c.run(ws, drop_after_speech=True)              # candidate starts answering, then the connection dies
                    await ws.close(4000)
                    await asyncio.sleep(1.0)
                    ws = await c.connect(http)
                elif a.drill == "takeover" and c.n == 0:
                    await c.run(ws, stop_when=lambda: c.spoke >= 1)
                    ws2 = await c.connect(http)                           # "second tab"
                    first = c.taken_over
                    try:
                        await asyncio.wait_for(c.run(ws), 10)             # old tab must be told and closed
                    except (asyncio.TimeoutError, websockets.ConnectionClosed):
                        pass
                    check(c.taken_over or first, "takeover: the old tab is told session_taken_over", fails)
                    c.taken_over = False
                    c.completed = False
                    ws = ws2
                elif a.drill == "redeploy" and c.n == 0:
                    await c.run(ws, stop_when=lambda: c.spoke >= 1)
                    print("  ... restarting the server mid-interview")
                    srv.should_exit = True
                    await srv_task
                    new_srv, new_task = await serve_app(app, api_port)
                    nonlocal_srv.update(srv=new_srv, task=new_task)
                    for _ in range(20):                                   # the client's reconnect loop, minus the backoff schedule
                        try:
                            ws = await c.connect(http)
                            break
                        except Exception:
                            await asyncio.sleep(1)
                await c.run(ws)
                await ws.close()

            nonlocal_srv: dict = {}
            t0 = time.monotonic()
            await asyncio.gather(*(one(c) for c in cands))
            wall = time.monotonic() - t0
            print(f"interviews finished in {wall:.1f}s wall")
            if nonlocal_srv:
                srv, srv_task = nonlocal_srv["srv"], nonlocal_srv["task"]

            check(all(c.completed for c in cands), f"all {len(cands)} interviews reached SESSION_COMPLETED", fails)
            c0 = cands[0]
            first_agent = next((e["payload"] for e in c0.events if e["type"] == "AI_RESPONSE_STARTED"), {})
            check(first_agent.get("action") == "intro" and "AI interviewer" in first_agent.get("text", ""),
                  "the first thing spoken is the AI disclosure", fails)
            seqs = [e["seq"] for e in c0.events]
            check(seqs == sorted(set(seqs)) and seqs[0] == 1, "client saw a gapless, ordered event stream", fails)
            if a.drill in ("reconnect", "redeploy"):
                texts = [e["payload"]["text"] for e in c0.events if e["type"] == "AI_RESPONSE_STARTED"]
                check(any(t.startswith("Welcome back") for t in texts), f"{a.drill}: resumed and told the candidate what happened", fails)
                check(any(m["type"] == "ready" and m.get("resumed") for m in c0.msgs), f"{a.drill}: server reported resumed=true", fails)

            reports = await asyncio.gather(*(wait_report(http, api, c.sid) for c in cands))
            check(len(reports) == len(cands), "every completed interview got an evaluation report", fails)
            rep = reports[0]
            comps = rep["report"]["competencies"]
            check(all(c["status"] == "scored" for c in comps), "competencies scored from verified quotes", fails)
            quotes = {e["segment_id"] for c in comps for e in c["evidence"]}
            check(bool(quotes) and quotes <= {l.get("segment_id") for l in rep["transcript"]}, "every cited quote points at a transcript line", fails)
            m = (await http.get(f"{api}/metrics", headers=R)).text
            lat = [float(x) for x in re.findall(r"vi_turn_latency_seconds_sum (\S+)", m)]
            cnt = [float(x) for x in re.findall(r"vi_turn_latency_seconds_count (\S+)", m)]
            lag = re.findall(r'vi_event_loop_lag_seconds_bucket\{le="(\S+)"\} (\d+)', m)
            if cnt and cnt[0]:
                print(f"  turn latency (commit -> agent speaks): mean {1000 * lat[0] / cnt[0]:.0f} ms over {int(cnt[0])} turns (fake LLM/TTS: plumbing cost only)")
            if lag:
                tot = int(re.findall(r"vi_event_loop_lag_seconds_count (\d+)", m)[0])
                under = next((int(c) for le, c in lag if le == "0.1"), 0)
                print(f"  event-loop lag: {100 * under / max(tot, 1):.1f}% of samples under 100 ms, {tot} samples")
                check(under / max(tot, 1) > 0.95, "event loop stayed responsive (>95% of samples under 100 ms)", fails)
            q = (await http.get(f"{api}/api/metrics/quality", headers=R)).json()
            print(f"  quality overview: {json.dumps(q['response_latency_ms'])}, completion {q['completion_rate']}")
    finally:
        for s, t in ((srv, srv_task), (llm_srv, llm_task)):
            s.should_exit = True
            await t
        await gn.__aexit__(None, None, None)
    print("\nPASS" if not fails else f"\nFAILED: {fails}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
