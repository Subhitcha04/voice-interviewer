"""What a recruiter sees for one interview: report, transcript, consent record, quality statistics, decision.

The report is the evaluation pipeline's own output (every score cites verified quotes). This module only ADDS the
context needed to check it: the transcript with the cited segments marked, and how the conversation itself went.
Quote -> transcript linking uses `seg_<event seq>`, the same ids the evaluator cited.
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import asyncpg

from app.observability import compute_quality
from app.product.service import ProductError, _j


def build_transcript(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    t0 = next((e["created_at"] for e in events if e["type"] == "SESSION_STARTED"), None)
    lines: list[dict[str, Any]] = []
    by_uid: dict[str, dict[str, Any]] = {}
    for e in events:
        p, t = e.get("payload") or {}, e["type"]
        at = int((e["created_at"] - t0).total_seconds() * 1000) if t0 else 0
        if t == "AI_RESPONSE_STARTED":
            line = {"role": "agent", "text": p.get("text", ""), "t_ms": at, "action": p.get("action"), "interrupted": False}
            lines.append(line)
            by_uid[str(p.get("utterance_id"))] = line
        elif t == "INTERRUPTED" and str(p.get("utterance_id")) in by_uid:
            ln = by_uid[str(p["utterance_id"])]
            ln["text"], ln["interrupted"] = p.get("spoken_text", ln["text"]), True     # what the candidate actually HEARD
        elif t == "TRANSCRIPT_FINAL" and p.get("text"):
            lines.append({"role": "candidate", "text": p["text"], "t_ms": at, "segment_id": f"seg_{e['seq']}",
                          "question_id": p.get("question_id")})
        elif t == "SESSION_PAUSED":
            lines.append({"role": "system", "text": "Connection lost, interview paused", "t_ms": at})
        elif t == "SESSION_RESUMED":
            lines.append({"role": "system", "text": "Candidate reconnected", "t_ms": at})
    return lines


async def build_review(pool: asyncpg.Pool, org: UUID, sid: UUID) -> dict[str, Any]:
    s = await pool.fetchrow(
        """SELECT s.id, s.state, s.time_used_ms, s.created_at, s.completed_at, s.config_snapshot, ca.name, ca.email, r.title
             FROM sessions s JOIN candidates ca ON ca.id = s.candidate_id
             JOIN interview_configs ic ON ic.id = s.config_id JOIN roles r ON r.id = ic.role_id
            WHERE s.id = $1 AND s.org_id = $2""", sid, org)
    if s is None:
        raise ProductError(404, "not_found")
    snap = _j(s["config_snapshot"])
    consent = await pool.fetchrow("SELECT granted, disclosure_version, created_at FROM consents WHERE session_id = $1 "
                                  "ORDER BY created_at DESC LIMIT 1", sid)
    rep = await pool.fetchrow("SELECT report, human_decision, decision_note, decided_at, created_at FROM evaluation_reports "
                              "WHERE session_id = $1 ORDER BY created_at DESC LIMIT 1", sid)
    fb = await pool.fetchrow("SELECT rating, comment FROM session_feedback WHERE session_id = $1", sid)
    rows = await pool.fetch("SELECT seq, type, payload, created_at FROM conversation_events WHERE session_id = $1 ORDER BY seq", sid)
    events = [{"seq": r["seq"], "type": r["type"], "payload": _j(r["payload"]), "created_at": r["created_at"]} for r in rows]
    job = None
    if rep is None and s["state"] == "COMPLETED":
        job = await pool.fetchrow("SELECT status, attempts FROM jobs WHERE idempotency_key = $1",
                                  f"evaluate_session:{sid}:{snap['rubric_version']}")
    report = _j(rep["report"]) if rep else None
    return {
        "session_id": str(sid), "state": s["state"], "role_title": s["title"],
        "candidate": {"name": s["name"], "email": s["email"]},
        "started_at": s["created_at"].isoformat(), "completed_at": s["completed_at"].isoformat() if s["completed_at"] else None,
        "consent": {"granted": consent["granted"], "version": consent["disclosure_version"],
                    "at": consent["created_at"].isoformat()} if consent else None,
        "labels": snap.get("labels", {}),
        "questions": [{"id": q["id"], "competency": q["competency"], "text": q["text"]} for q in snap["questions"]],
        "evaluation": ("ready" if report else "failed" if job and job["status"] == "dead"
                       else "pending" if s["state"] == "COMPLETED" else "not_available"),
        "report": report,
        "decision": {"value": rep["human_decision"], "note": rep["decision_note"],
                     "at": rep["decided_at"].isoformat() if rep["decided_at"] else None} if rep else None,
        "transcript": build_transcript(events),
        "quality": compute_quality(events, duration_s=float(snap["duration_s"]), time_used_ms=int(s["time_used_ms"] or 0)),
        "candidate_feedback": {"rating": fb["rating"], "comment": fb["comment"]} if fb else None,
    }


async def quality_overview(pool: asyncpg.Pool, org: UUID, days: int = 7) -> dict[str, Any]:
    """Fleet-level conversation quality straight from SQL (no per-session event loading)."""
    days = max(1, min(int(days), 90))
    lat = await pool.fetchrow(
        """WITH commits AS (
               SELECT e.session_id, e.seq, e.created_at FROM conversation_events e JOIN sessions s ON s.id = e.session_id
                WHERE e.type = 'ANSWER_COMMITTED' AND s.org_id = $1 AND e.created_at > now() - make_interval(days => $2)),
             resp AS (
               SELECT EXTRACT(EPOCH FROM (min(r.created_at) - c.created_at)) * 1000 AS ms
                 FROM commits c JOIN conversation_events r ON r.session_id = c.session_id AND r.seq > c.seq AND r.type = 'AI_RESPONSE_STARTED'
                GROUP BY c.session_id, c.seq, c.created_at)
           SELECT count(*) AS n, percentile_cont(0.5) WITHIN GROUP (ORDER BY ms) AS p50,
                  percentile_cont(0.95) WITHIN GROUP (ORDER BY ms) AS p95 FROM resp""", org, days)
    ses = await pool.fetch(
        "SELECT state, count(*) AS n FROM sessions WHERE org_id = $1 AND created_at > now() - make_interval(days => $2) GROUP BY state", org, days)
    ev = await pool.fetch(
        """SELECT e.type, count(*) AS n FROM conversation_events e JOIN sessions s ON s.id = e.session_id
            WHERE s.org_id = $1 AND e.created_at > now() - make_interval(days => $2)
              AND e.type IN ('INTERRUPTED','SESSION_PAUSED','SESSION_RESUMED') GROUP BY e.type""", org, days)
    llm_failed = await pool.fetchval(
        """SELECT count(*) FROM conversation_events e JOIN sessions s ON s.id = e.session_id
            WHERE s.org_id = $1 AND e.created_at > now() - make_interval(days => $2)
              AND e.type = 'AGENT_DECISION' AND e.payload->>'rule' = 'LLM_FAILED'""", org, days)
    fb = await pool.fetchrow("SELECT avg(rating)::float AS avg, count(*) AS n FROM session_feedback f JOIN sessions s ON s.id = f.session_id "
                             "WHERE s.org_id = $1 AND f.created_at > now() - make_interval(days => $2)", org, days)
    ev_map = {r["type"]: r["n"] for r in ev}
    states = {r["state"]: r["n"] for r in ses}
    done, total = states.get("COMPLETED", 0), sum(v for k, v in states.items() if k != "CONSENT_DECLINED")
    return {
        "window_days": days,
        "response_latency_ms": {"p50": round(lat["p50"]) if lat["p50"] is not None else None,
                                "p95": round(lat["p95"]) if lat["p95"] is not None else None, "turns": lat["n"]},
        "sessions": states, "completion_rate": round(done / total, 3) if total else None,
        "interruptions": ev_map.get("INTERRUPTED", 0), "disconnects": ev_map.get("SESSION_PAUSED", 0),
        "resumes": ev_map.get("SESSION_RESUMED", 0), "llm_failures": llm_failed,
        "candidate_rating": {"avg": round(fb["avg"], 2) if fb["avg"] is not None else None, "n": fb["n"]},
    }
