"""Event Store: the one entry point for anything that must survive a crash (ADR D3).

    append_event(...)  = ONE transaction:
        UPDATE sessions SET last_seq = last_seq + 1, version = version + 1 [, state = ...]
               WHERE id = :sid AND lease_epoch = :epoch [AND version = :v]   -- fence + optimistic lock
        INSERT conversation_events (..., seq)

Side effects (TTS, sending to the client) happen only AFTER this returns, so the DB is
always ahead of or equal to what the client has seen.
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import asyncpg


class StaleLease(Exception):
    """Our lease_epoch no longer matches: another instance owns the session. Stop immediately."""


class VersionConflict(Exception):
    """expected_version did not match: reload the session row and re-decide."""


# Whitelist: column names are interpolated into SQL, so they must never come from outside.
_STATE_COLS = {
    "state", "resume_state", "current_question_id", "probe_depth", "time_used_ms",
    "pause_total_ms", "generation_epoch", "modality", "completed_at", "started_at",
}
_JSONB_COLS = {"coverage", "timers"}


async def _existing_seq(conn: asyncpg.Connection, client_event_id: UUID) -> int | None:
    return await conn.fetchval("SELECT seq FROM conversation_events WHERE client_event_id = $1", client_event_id)


async def append_event(
    conn: asyncpg.Connection,
    *,
    session_id: UUID,
    lease_epoch: int,
    type: str,
    payload: dict[str, Any] | None = None,
    generation_epoch: int = 0,
    client_event_id: UUID | None = None,
    state_update: dict[str, Any] | None = None,
    expected_version: int | None = None,
) -> int:
    """Append one event and (optionally) update session state atomically. Returns seq.

    Idempotent for client events: re-sending the same client_event_id returns the original seq.
    """
    if client_event_id is not None:
        seq = await _existing_seq(conn, client_event_id)
        if seq is not None:
            return seq

    sets = ["last_seq = last_seq + 1", "version = version + 1"]
    args: list[Any] = [session_id, lease_epoch]
    for col, val in (state_update or {}).items():
        if col not in _STATE_COLS and col not in _JSONB_COLS:
            raise ValueError(f"column not updatable via state_update: {col}")
        args.append(json.dumps(val) if col in _JSONB_COLS else val)
        sets.append(f"{col} = ${len(args)}" + ("::jsonb" if col in _JSONB_COLS else ""))
    where = "id = $1 AND lease_epoch = $2"
    if expected_version is not None:
        args.append(expected_version)
        where += f" AND version = ${len(args)}"

    sql = f"UPDATE sessions SET {', '.join(sets)} WHERE {where} RETURNING last_seq"
    try:
        async with conn.transaction():
            seq = await conn.fetchval(sql, *args)
            if seq is None:
                # Distinguish the two causes so callers react correctly.
                owner_epoch = await conn.fetchval("SELECT lease_epoch FROM sessions WHERE id = $1", session_id)
                if owner_epoch is None:
                    raise LookupError(f"no such session {session_id}")
                if owner_epoch != lease_epoch:
                    raise StaleLease(f"epoch {lease_epoch} != current {owner_epoch}")
                raise VersionConflict(f"version != {expected_version}")
            await conn.execute(
                """INSERT INTO conversation_events
                       (session_id, seq, client_event_id, type, payload, generation_epoch, lease_epoch)
                   VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7)""",
                session_id, seq, client_event_id, type, json.dumps(payload or {}), generation_epoch, lease_epoch,
            )
            return seq
    except asyncpg.UniqueViolationError:
        # Lost a race with the same client_event_id. The transaction (incl. the seq bump)
        # rolled back, so the original event is the answer.
        if client_event_id is not None:
            seq = await _existing_seq(conn, client_event_id)
            if seq is not None:
                return seq
        raise


async def events_after(conn: asyncpg.Connection, session_id: UUID, after_seq: int, limit: int = 1000) -> list[dict]:
    """Replay for reconnect (Scenario D/E). Client applies strictly seq == last_applied + 1."""
    rows = await conn.fetch(
        """SELECT seq, event_id, type, payload, generation_epoch, created_at
             FROM conversation_events
            WHERE session_id = $1 AND seq > $2
            ORDER BY seq LIMIT $3""",
        session_id, after_seq, limit,
    )
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = json.loads(d["payload"]) if isinstance(d["payload"], str) else d["payload"]
        out.append(d)
    return out
