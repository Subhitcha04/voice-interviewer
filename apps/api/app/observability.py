"""Tiny dependency-free metrics (Prometheus text format) + the quality statistics recruiters and operators read.

Why hand-rolled: three metric types and one render function are ~80 lines; a client library would add a dependency and
global registry behaviour we would have to work around in tests. Counters here are PER PROCESS; Prometheus sums across pods.

What to watch (see docs/OPERATIONS.md):
  vi_turn_latency_seconds      answer committed -> agent starts speaking (LLM + TTS first chunk). The responsiveness number.
  vi_event_loop_lag_seconds    how late the event loop wakes up. THE saturation signal for a gateway pod: when it climbs
                               the pod is full, whatever its CPU says.
  vi_ws_connections            live interviews on this pod.
  vi_ws_close_total{code}      why connections end (1000 normal, 4001 lease, 4429 slow client, 1011 internal...).
"""
from __future__ import annotations

import asyncio
import math
import time
from collections import defaultdict
from typing import Any

_BUCKETS = (0.05, 0.1, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0)


def _lbl(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{str(v).replace(chr(92), "").replace(chr(34), "")}"' for k, v in sorted(labels.items())) + "}"


class Metrics:
    def __init__(self) -> None:
        self.counters: dict[tuple[str, tuple], float] = defaultdict(float)
        self.gauges: dict[str, float] = defaultdict(float)
        self.hist: dict[str, dict[str, Any]] = {}
        self.help: dict[str, str] = {}

    def inc(self, name: str, n: float = 1.0, **labels: str) -> None:
        self.counters[(name, tuple(sorted(labels.items())))] += n

    def gauge_add(self, name: str, n: float) -> None:
        self.gauges[name] += n

    def gauge_set(self, name: str, v: float) -> None:
        self.gauges[name] = v

    def observe(self, name: str, v: float) -> None:
        h = self.hist.setdefault(name, {"b": [0] * len(_BUCKETS), "sum": 0.0, "n": 0, "max": 0.0})
        for i, ub in enumerate(_BUCKETS):
            if v <= ub:
                h["b"][i] += 1
        h["sum"] += v
        h["n"] += 1
        h["max"] = max(h["max"], v)

    def quantile(self, name: str, q: float) -> float | None:
        """Bucket-upper-bound estimate (what Prometheus would give): good enough to eyeball, exact values are in the DB."""
        h = self.hist.get(name)
        if not h or not h["n"]:
            return None
        want = q * h["n"]
        for ub, c in zip(_BUCKETS, h["b"]):
            if c >= want:
                return ub
        return h["max"]

    def render(self) -> str:
        out: list[str] = []
        for (name, labels), v in sorted(self.counters.items()):
            out.append(f"{name}{_lbl(dict(labels))} {v:g}")
        for name, v in sorted(self.gauges.items()):
            out.append(f"{name} {v:g}")
        for name, h in sorted(self.hist.items()):
            for ub, c in zip(_BUCKETS, h["b"]):
                out.append(f'{name}_bucket{{le="{ub:g}"}} {c}')
            out.append(f'{name}_bucket{{le="+Inf"}} {h["n"]}')
            out.append(f"{name}_sum {h['sum']:.6f}")
            out.append(f"{name}_count {h['n']}")
        return "\n".join(out) + "\n"


METRICS = Metrics()


async def loop_lag_monitor(m: Metrics = METRICS, interval_s: float = 0.5) -> None:
    """Sleeps `interval_s` and records how much LATER than that it actually woke up."""
    while True:
        t0 = time.monotonic()
        await asyncio.sleep(interval_s)
        lag = max(0.0, time.monotonic() - t0 - interval_s)
        m.observe("vi_event_loop_lag_seconds", lag)
        m.gauge_set("vi_event_loop_lag_last_seconds", lag)


# --------------------------------------------------------------------------- per-interview quality (pure)
def _pct(xs: list[float], q: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))
    return round(s[k], 1)


def _words(t: str) -> int:
    return len(t.split())


def compute_quality(events: list[dict[str, Any]], *, duration_s: float, time_used_ms: int) -> dict[str, Any]:
    """Conversation-quality numbers for ONE interview from its durable event log (each event needs `created_at`: datetime).

    response_latency  ANSWER_COMMITTED -> AI_RESPONSE_STARTED  (what WE add: LLM + TTS first audio)
    hold              last TRANSCRIPT_FINAL -> ANSWER_COMMITTED (the deliberate end-of-turn wait)
    Not measured here (no server-side signal): the speech-end -> provider final lag (~0.9 s at the default 600 ms silence
    window, see PROVIDER_FACTS.md) and network/playout delay. Add both for the candidate's perceived pause.
    """
    lat, hold = [], []
    last_final_at = None
    pending_commit = None
    counts: dict[str, int] = defaultdict(int)
    rules: dict[str, int] = defaultdict(int)
    agent_words = cand_words = 0
    for e in events:
        t, at, p = e["type"], e["created_at"], e.get("payload") or {}
        counts[t] += 1
        if t == "TRANSCRIPT_FINAL":
            last_final_at = at
            cand_words += _words(p.get("text", ""))
        elif t == "ANSWER_COMMITTED":
            if last_final_at is not None:
                hold.append((at - last_final_at).total_seconds() * 1000)
            pending_commit = at
        elif t == "AI_RESPONSE_STARTED":
            agent_words += _words(p.get("text", ""))
            if pending_commit is not None:
                lat.append((at - pending_commit).total_seconds() * 1000)
                pending_commit = None
        elif t == "AGENT_DECISION":
            counts["decision:" + str(p.get("action"))] += 1
            rules[str(p.get("rule"))] += 1
    budget_ms = duration_s * 1000
    return {
        "response_latency_ms": {"p50": _pct(lat, 0.5), "p95": _pct(lat, 0.95), "max": _pct(lat, 1.0), "n": len(lat)},
        "hold_ms": {"p50": _pct(hold, 0.5), "p95": _pct(hold, 0.95), "n": len(hold)},
        "candidate_turns": counts["ANSWER_COMMITTED"],
        "probes": counts["decision:probe"], "clarifications": counts["decision:clarify_question"],
        "reprompts": counts["decision:reprompt_unclear"], "redirects": counts["decision:redirect"],
        "interruptions_by_candidate": counts["INTERRUPTED"],
        "disconnects": counts["SESSION_PAUSED"], "resumes": counts["SESSION_RESUMED"],
        "llm_failures": counts["LLM_FAILED"] + rules.get("LLM_FAILED", 0),
        "agent_to_candidate_word_ratio": round(agent_words / cand_words, 2) if cand_words else None,
        "time_used_min": round(time_used_ms / 60000, 1),
        "budget_used_pct": round(100 * time_used_ms / budget_ms, 1) if budget_ms else None,
        "decision_rules": dict(rules),
    }
