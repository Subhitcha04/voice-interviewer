# Blueprint index

Navigation map for `docs/BLUEPRINT.md` (v1.0, 2,214 lines, escaped-markdown: headers are `\##`).
Built in slice S0 so later sessions read ONLY the line ranges their slice names, never the whole file.
Line ranges are inclusive and include the blank lines after each heading. Re-run the header scan if the
blueprint is edited: `grep -nE '^\\#{1,4} ' docs/BLUEPRINT.md`.

## Sections (line range — summary)

| Lines | Section | Summary |
|---|---|---|
| 1–28 | Title + provider-fact sourcing | VERIFIED = Gnani docs (18 Dec 2026); everything else is ASSUMPTION with a Day-1 test. |
| 29–60 | 1. Executive summary | Modular FastAPI monolith: Voice Gateway, Interview Engine, Event Store, Job Runner. Three bets, three risks. |
| 61–170 | 2. Problem decomposition | Sub-problems and design principles (e.g. Pub/Sub never for must-arrive messages). |
| 171–250 | 3. Requirements | FR-1..14 (table 183–209) and NFR-1..12 targets (table 221–243). |
| 251–300 | 4. Architecture Decision Records | D1..D11 (table 259–279); custom-state-machine rationale 283–293. |
| 301–330 | 5. Final technology stack | Next.js/TS front, Python 3.12/FastAPI back, Gnani voice, Groq+Gemini LLMs, Postgres 16. |
| 331–378 | 6. High-level architecture | Component/deployment overview of the monolith's web + worker roles. |
| 379–462 | 7. Detailed component architecture | Per-module responsibilities and boundaries. |
| 463–796 | 8. Real-time voice pipeline | How audio flows browser ↔ gateway ↔ Gnani; scenarios; recovery. |
| 467–486 | 8.1 Flow and where Gnani sits | Where STT/TTS attach in the turn. |
| 487–538 | 8.2 Provider capability table | What Gnani STT/TTS do and don't give (finals only, no partials, 20 TTS conns). |
| 539–576 | 8.3 Pipeline diagram | Sequence of a turn. |
| 577–750 | 8.4 Scenarios | A Normal turn 581–604; B Barge-in 605–624; C Silence/unclear 625–652; D Network disconnect 653–672; E Browser refresh 673–692; F Backend restart 693–714; G Latency budget 715–750. |
| 751–796 | 8.5 Interruption and recovery state flow | State flow for cancellation + resume. |
| 797–1118 | 9. AI agent architecture | Config, planning, deterministic-vs-LLM split, prompts, schema, guardrails. |
| 801–854 | 9.1 Role-specific interview configuration | Config JSON shape (competencies, rubric, question bank). |
| 855–862 | 9.2 Competency mapping and question selection | Map questions → competencies. |
| 863–884 | 9.3 Time planning algorithm | Allocate interview minutes across questions. |
| 885–916 | 9.4 Deterministic vs LLM decisions | Which facts are code's, which are the LLM's. |
| 917–958 | 9.5 Action selection | sufficient / clarify / probe / next / skip. |
| 959–974 | 9.6 System prompt responsibilities (live Turn Analyst) | What the live prompt must do. |
| 975–1022 | 9.7 Structured output schema | `TurnJudgment` schema (drives S5 LLM adapters). |
| 1023–1030 | 9.8 Tool-calling responsibilities | Tool surface for the agent. |
| 1031–1038 | 9.9 Conversation memory | What the agent remembers across turns. |
| 1039–1058 | 9.10 Guardrails | Leak filter, utterance checks (→ `app/agent/guardrails.py`). |
| 1059–1082 | 9.11 Retry strategy, token and latency budgets | One repair retry, hard timeouts, fallback utterance. |
| 1083–1118 | 9.12 Example interaction with a follow-up | Worked turn example. |
| 1119–1222 | 10. Interview state machine | Mermaid diagram 1123–1169; transition table 1177–1213. The spec for `decide()`/runner (S2). |
| 1223–1404 | 11. Evaluation architecture | Three Gemini passes, verbatim evidence, reconcile/gate/aggregate (S6). |
| 1405–1536 | 12. Database design | Tables, constraints (unique seq, unique client_event_id), `org_id` everywhere. |
| 1537–1680 | 13. API and event contracts | REST table 1549–1589; event envelope JSON 1597–1629; event table 1637–1661; dup/order rules 1665–1673. |
| 1681–1778 | 14. Scalability | Named scale triggers for Redis/broker/WebRTC; batching/partitioning limits. |
| 1779–1850 | 15. Security and observability | Token hashing, TLS, tenant isolation; Prometheus/OTel/JSON logs. |
| 1851–1934 | 16. Frontend architecture (Next.js) | Capture/playback worklets, reducer FSM, recruiter/candidate apps (S4, S7). |
| 1935–1984 | 17. Monorepo structure | `apps/`, module layout, import-boundary rules. |
| 1985–2086 | 18. Implementation roadmap | Blueprint's own phase plan (the authoritative slice list is docs/BUILD_PLAN.md). |
| 2087–2158 | 19. Testing | Test strategy: pure-function units, fakes, chaos/recovery, golden set. |
| 2159–2192 | 20. Critical risks and mitigations | Top risks (no partials, TTS concurrency, scoring drift) and mitigations. |
| 2193–2214 | 21. Final architecture summary | Wrap-up. |

## Numbered requirements

- Functional **FR-1 … FR-14** — table at lines **183–209**.
- Non-functional **NFR-1 … NFR-12** (targets) — table at lines **221–243**. Key ones: NFR-1 answer→first audio p50≤2.0s/p95≤3.2s; NFR-2 barge-in p95≤300ms; NFR-3 zero committed turns lost; NFR-7 zero unverifiable evidence; NFR-8 score consistency on golden set.

## Architecture Decision Records (ADRs) — table 259–279

D1 Service topology (modular monolith) · D2 Media transport (WebSocket) · D3 Sync vs event-driven (hybrid) ·
D4 Orchestration state (stateful + durable snapshot) · D5 Database (PostgreSQL 16) · D6 Messaging (Postgres queue → Redis Streams later) ·
D7 Agent framework (custom state machine; rationale 283–293) · D8 VAD placement (Gnani server VAD + client meter) ·
D9 STT/TTS mode (streaming both) · D10 LLM selection (Groq turns, Gemini eval) · D11 Session ownership (Postgres lease + fencing epoch).

## State-machine states — §10 (diagram 1123–1169, transitions 1177–1213)

CREATED · CONSENT_PENDING · CONSENT_DECLINED (terminal) · READY · ASKING_QUESTION · LISTENING · PROCESSING_ANSWER ·
REPROMPTING · PROBING · NEXT_QUESTION · COMPLETING · COMPLETED (terminal) · PAUSED (enterable from any active state) ·
ABANDONED (terminal) · FAILED_PROVIDER.
Transition table (From · Event · Guard · To · Action · Decided-by) at 1177–1213 — note every transition is "Decided by Code";
the LLM only *proposes* at PROCESSING_ANSWER (JUDGMENT_READY), code calls `decide()`.

## API and event contracts — §13 (1537–1680)

- **REST** endpoints (prefix `/v1`), table **1549–1589**. Live channel: `WS /ws/sessions/{id}?ticket=` (1575); replay fallback `GET /sessions/{id}/events?after_seq=` (1577); one-time 30s WS ticket `GET /sessions/{id}/ws-ticket` (1573).
- **Event envelope** JSON schema — **1597–1629** (required: event_id, session_id, seq, timestamp, type, payload; seq server-assigned/null on client events; client_event_id for idempotency; generation_epoch for fencing).
- **Event table** (name · direction · payload · persisted?) — **1637–1661**. Incl. SESSION_STARTED, CONSENT_GRANTED, AUDIO_STARTED, TRANSCRIPT_PARTIAL (**not emitted with Gnani** — finals only), TRANSCRIPT_FINAL, AI_RESPONSE_STARTED/COMPLETED, INTERRUPTED, SESSION_PAUSED/RESUMED, CONNECTION_LOST, SESSION_COMPLETED, plus supporting events.
- **Duplicate / out-of-order handling** — **1665–1673** (last_applied_seq + RESYNC; client_event_id unique insert; stale generation_epoch dropped; audio frames carry frame_index, not seq).
