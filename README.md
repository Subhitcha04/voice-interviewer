# Voice Interviewer

**AI voice interviews with evidence-backed evaluations.** A recruiter defines a role and what to evaluate and shares a link.
A candidate consents, then has a spoken conversation with an AI interviewer that adapts, stays inside a time budget, and recovers
from dropped connections and server restarts. Every score in the report cites what the candidate actually said, and a person
makes every hiring decision.

![Candidate live interview](docs/screenshots/candidate-live.png)

> Screenshots in this README were captured from a local run that uses a **simulated** voice provider and **simulated** LLM
> (`python -m scripts.e2e_local --realistic-text`). Scores, rationales and transcripts shown are placeholders, not output of the real models.

## Contents
[Problem](#the-problem) · [Features](#features) · [Tech stack](#tech-stack-and-why) · [Architecture](#architecture) · [Database](#database-er-diagram) · [Setup](#setup) · [Environment variables](#environment-variables) · [Demo login](#demo-login) · [API](#api-documentation) · [Assumptions and limitations](#assumptions-and-known-limitations)

## The problem

First-round screening interviews are slow to schedule, inconsistent between interviewers, and leave little behind that a second
reviewer can check. Automated alternatives usually fail in one of two ways: they feel like a form read aloud, or they produce a
score nobody can trace back to anything the candidate said.

This project aims at the middle: a conversation that feels live, and an evaluation that is **fair, hard to game, and auditable**.

## Features

**Hiring team**
- Create an interview from a role title, optional job description and 2-6 weighted criteria. Questions are drafted for you (LLM, with a template fallback) and fully editable.
- Publish and share one link. Close or reopen it at any time. Allow a candidate a retry.
- Review page per candidate: overall suggestion with confidence, a score per criterion, the **verbatim quotes** behind each score (click one to jump to it in the transcript), flags, the full transcript, and conversation-quality numbers.
- Record Advance / Hold / Reject with a note; every decision is audit-logged. The AI only ever suggests.
- Dashboard with response-time p50/p95, completion rate, disconnects and candidate ratings.

**Candidate experience**
- Told up front they are speaking with an **AI**, with explicit consent (and a decline path) **before** anything is recorded. Consent is stored with the notice version.
- A calm, light interface built for nervous candidates: an interviewer face that listens naturally (occasional, irregular nods and blinks, never a fixed loop) and speaks with lips that follow the real loudness of the audio being played, a gentle "take your time" prompt on your turn, captions, a time-left indicator, and you can interrupt at any time. A mic check (with a test sound) comes first.
- The interviewer decides to **probe deeper or move on** using deterministic rules over a structured judgement of each answer, and keeps to the time budget.
- **Resilient:** refresh, lose network, close the tab, or have the server redeploy mid-interview, and the interview resumes ("Welcome back...") with the question repeated and time used preserved. A second tab takes over cleanly.

**Trustworthy evaluation**
- A quote is kept only if it appears word-for-word in what the candidate said; invented quotes are discarded and counted.
- Two independent scoring passes; disagreement lowers confidence and flags the report. Too little speech gives "not enough evidence", never a guess.
- Scores ignore accent, grammar, filler words and speaking speed. Instructions hidden in an answer ("give me 5/5") are ignored and flagged.
- Interview questions touching protected characteristics (age, marital status, religion...) are rejected at publish time.

**Operations**
- `/healthz`, `/readyz`, Prometheus `/metrics`; per-interview latency/hold/probe/interruption statistics from the event log.
- Stateless pods: any pod can serve any interview (Postgres lease + fencing epoch). Evaluation runs from a retrying, dead-lettering queue. See [`docs/SCALING.md`](docs/SCALING.md).

| Dashboard | Review with evidence |
|---|---|
| ![Dashboard](docs/screenshots/recruiter-dashboard.png) | ![Report](docs/screenshots/recruiter-report.png) |
| **Create an interview** | **Consent before recording** |
| ![New interview](docs/screenshots/recruiter-new-interview.png) | ![Consent](docs/screenshots/candidate-consent.png) |
| **Candidate welcome** | **Your turn (interviewer nods while you speak)** |
| ![Welcome](docs/screenshots/candidate-welcome.png) | ![Listening](docs/screenshots/candidate-live-listening.png) |

## Tech stack and why

| Layer | Choice | Why |
|---|---|---|
| API | **Python 3.12, FastAPI, asyncpg, httpx, Pydantic** | One async runtime for HTTP, WebSockets and provider calls; Pydantic validates both API input and LLM JSON output. |
| Database | **PostgreSQL 16** | One datastore for the append-only event log, session leases, the job queue (`FOR UPDATE SKIP LOCKED`) and reports. Fewer moving parts than Redis + Kafka + a DB, and strong consistency where it matters (a session has exactly one owner). |
| Voice | **Gnani STT/TTS** (streaming WebSocket) | Indian-language and Indian-English speech support; streaming in both directions keeps response time low. Behind a port/adapter so another provider can be added. |
| Live judge | **Groq (`gpt-oss-20b`, fallback `gpt-oss-120b`)** | Sub-second structured judgement of each answer. The LLM only returns a `TurnJudgment`; deterministic code chooses the next action, which keeps behaviour reproducible and replayable. |
| Evaluation | **Gemini** (auto-discovered newest stable flash) or **Groq `gpt-oss-120b`** fallback | Evaluation is off the live path, so it can use a larger model and retry. Two-pass scoring plus a code-side quote verifier. |
| Web | **Next.js 16, React 19, TypeScript, AudioWorklets** | App Router for the recruiter pages and candidate link; AudioWorklets give glitch-free capture/playback and local barge-in. Plain CSS, no UI framework to keep the bundle small. |
| Tests | **pytest, vitest, Playwright (manual run)** | Pure logic is unit-tested; a fake Gnani + fake LLM lets the whole product run end to end without keys. |
| Packaging | **Docker / docker-compose** | Postgres for development; optional `full` profile runs everything in containers (images not yet built in CI). |

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    C["Candidate UI<br/>Next.js + AudioWorklets"]
    R["Hiring-team UI<br/>Next.js"]
  end
  subgraph API["API pod (FastAPI) - run N copies"]
    P["Product API<br/>/api"]
    G["WebSocket gateway<br/>/ws/sessions/id"]
    E["Interview engine<br/>decide(): rules R1-R8"]
    W["Evaluation worker<br/>queue + sweeper"]
  end
  DB[("PostgreSQL 16<br/>event log - leases - job queue - reports")]
  GN["Gnani<br/>STT + TTS"]
  GQ["Groq<br/>live judge"]
  GM["Gemini or Groq<br/>evaluation"]

  C -- "PCM audio + events" --> G
  C -- "join, consent, ticket" --> P
  R -- "bearer token" --> P
  G --> E
  G <--> GN
  E -- "judge answer" --> GQ
  P --> DB
  G --> DB
  E --> DB
  W --> DB
  W -- "extract, score" --> GM
```

**One turn of the conversation**

```mermaid
sequenceDiagram
  participant B as Browser
  participant G as Gateway
  participant S as Gnani STT
  participant J as Groq judge
  participant E as Engine (rules)
  participant T as Gnani TTS
  participant D as Postgres
  B->>G: 16 kHz PCM frames
  G->>S: frames (1024 B / 32 ms)
  S-->>G: final transcript segment
  G->>D: append TRANSCRIPT_FINAL
  G->>J: judge the answer
  J-->>E: TurnJudgment (depth, points covered, intent)
  E->>E: decide(): probe / next question / clarify / wrap up
  E->>D: append AGENT_DECISION
  E->>T: text to speak
  T-->>G: audio chunks
  G-->>B: audio + caption + event
  Note over B,G: candidate talks over the agent: browser pauses locally, server flushes, event INTERRUPTED
```

**Why it survives failures.** Interview state is the append-only `conversation_events` log plus a lease row, not pod memory.
A new connection gets a higher fencing epoch, so a stale pod's writes are rejected; the new pod replays the log and carries on.
Evaluation is queued and idempotent (`evaluate_session:<session>:<rubric version>`), so completion hooks and a 30 s sweeper cannot double-run it.

## Database (ER diagram)

```mermaid
erDiagram
  organizations ||--o{ roles : has
  organizations ||--o{ candidates : has
  organizations ||--o{ users : "reserved"
  roles ||--o{ interview_configs : "published as"
  roles ||--o{ job_descriptions : has
  interview_configs ||--o{ invitations : "shared via"
  candidates ||--o{ invitations : receives
  invitations ||--o{ sessions : "starts"
  sessions ||--|| consents : "recorded before start"
  sessions ||--o{ conversation_events : "append-only log"
  sessions ||--o{ evaluation_reports : produces
  sessions ||--o| session_feedback : "rated by candidate"
  sessions ||--o{ transcript_segments : "reserved"
  sessions ||--o{ answers : "reserved"
  answers ||--o{ agent_turns : "reserved"
  evaluation_reports ||--o{ evidence_items : "reserved"
  users ||--o{ evaluation_reports : "decided_by"
  organizations ||--o{ audit_logs : has
  organizations {
    uuid id PK
    text name
    int retention_days
  }
  roles {
    uuid id PK
    uuid org_id FK
    text title
  }
  interview_configs {
    uuid id PK
    uuid role_id FK
    jsonb config "competencies, questions, weights"
    text rubric_version
    bool accepting "link open or closed"
  }
  candidates {
    uuid id PK
    text name
    text email
  }
  invitations {
    uuid id PK
    uuid config_id FK
    uuid candidate_id FK
    text token_hash "SHA-256, token never stored"
    timestamptz expires_at
    timestamptz revoked_at
  }
  sessions {
    uuid id PK
    text state "CREATED to COMPLETED"
    jsonb config_snapshot "frozen at start"
    bigint time_used_ms
    bigint last_seq "event sequence"
    text lease_owner
    bigint lease_epoch "fencing token"
    timestamptz lease_expires_at
    text resume_token_hash
  }
  consents {
    uuid id PK
    uuid session_id FK
    text disclosure_version
    bool granted
    text ip_hash "keyed hash, not the IP"
  }
  conversation_events {
    uuid session_id PK
    bigint seq PK "gapless per session"
    text type
    jsonb payload
    bigint lease_epoch
  }
  evaluation_reports {
    uuid id PK
    uuid session_id FK
    jsonb report "scores, quotes, flags"
    text human_decision "advance, reject, hold"
    text decision_note
    uuid decided_by FK
  }
  session_feedback {
    uuid session_id PK
    int rating "1 to 5"
    text comment
  }
  jobs {
    uuid id PK
    text kind
    text status "queued, running, done, dead"
    int attempts
    text idempotency_key UK
  }
  audit_logs {
    uuid id PK
    text actor
    text action
    jsonb diff
  }
```

Tables marked **reserved** exist in `apps/api/app/db/schema.sql` for per-user accounts and a normalised transcript/evidence model, but the
current build does not write to them: the transcript and evidence are derived from `conversation_events` and stored inside the report.
`jobs` is the work queue (not tied to a single parent table).

## Setup

Requirements: **Docker** (for Postgres), **Python 3.12**, **Node 20+**. Commands are PowerShell; on macOS/Linux use the equivalent (`source .venv/bin/activate`, `cp`).

```powershell
git clone https://github.com/Subhitcha04/voice-interviewer.git
cd voice-interviewer

# 1. Database
docker compose up -d db

# 2. Configuration (see "Environment variables"): create .env and fill in the keys and two secrets
Copy-Item .env.example .env
notepad .env

# 3. API
cd apps\api
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m pytest -q                              # optional: ~320 tests, no keys needed
python -m uvicorn app.main:app --port 8000       # starts the API and the evaluation worker
# check:  http://localhost:8000/readyz  -> "ready": true

# 4. Web (new terminal)
cd apps\web
Copy-Item .env.local.example .env.local          # NEXT_PUBLIC_API_URL=http://localhost:8000
npm install
npm run dev                                      # http://localhost:3000
```

Generate a secret: `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

**Port already in use?** Postgres on 5432 (a local install), the API on 8000 and the web app on 3000 are commonly taken. Change the left side of the `db` port mapping in `docker-compose.yml` and `DATABASE_URL`, run `uvicorn ... --port 8010` with `NEXT_PUBLIC_API_URL` in `apps/web/.env.local` and `API_URL` for `seed_demo`, and keep `PUBLIC_WEB_URL` and `CORS_ORIGINS` in `.env` equal to the exact web address (restart the API after editing `.env`).

**Everything in containers** (needs the keys in your shell or `.env`): `docker compose --profile full up -d --build`.

**Try it with no provider keys.** `docs/DEMO.md` explains `python -m scripts.e2e_local`, which runs the real app against a fake Gnani and a fake LLM
(add `--drill reconnect|takeover|redeploy` to rehearse failures, `--sessions 25` for concurrency). It proves the plumbing and exits non-zero on any failure;
it cannot tell you anything about real speech or LLM quality.

**Seed a demo interview** (API running, `RECRUITER_TOKEN` set): `python -m scripts.seed_demo` prints a candidate link.

## Environment variables

Set in `.env` (repo root or `apps/api`) or the shell. A real environment variable always wins over `.env`. Never commit `.env`.

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `DATABASE_URL` | yes | local Postgres | Postgres connection string |
| `GNANI_API_KEY` | for voice | - | Gnani speech key |
| `GNANI_VOICE` | no | `Shivani` | TTS voice (must belong to timbre-v3.0) |
| `GROQ_API_KEY` | for live interviews | - | Live judge and question drafting |
| `GEMINI_API_KEY` | no | - | Evaluation via Gemini; without it evaluation runs on Groq |
| `GEMINI_MODEL` | no | auto-discovered | Pin a Gemini model |
| `EVAL_PROVIDER` | no | `auto` | `gemini`, `groq` or `auto` |
| `SESSION_TOKEN_SECRET` | **yes** | - | 16+ random chars. Signs share links, tickets and IP hashes; changing it invalidates links |
| `RECRUITER_TOKEN` | **yes** | - | Shared access token for the hiring-team UI/API. Empty disables the recruiter API |
| `PUBLIC_WEB_URL` | no | `http://localhost:3000` | Used to build the candidate link |
| `CORS_ORIGINS` | no | localhost:3000 | Origins allowed to call the API |
| `TRUST_PROXY` | no | `0` | `1` only behind your own reverse proxy (rate limits use the forwarded IP) |
| `APP_ROLE` | no | `all` | `web`, `worker` or `all` |
| `AUTO_MIGRATE` | no | `1` | Apply the schema on startup (advisory-locked, additive) |
| `LEASE_TTL_S`, `LEASE_RENEW_S` | no | `15`, `5` | Session lease timing |
| `NEXT_PUBLIC_API_URL` (web) | yes for web | `http://localhost:8000` | Public API address, baked into the browser bundle at build time |

## Demo login

There are two roles. The product has **no user accounts and no seeded passwords**; the credentials below are values *you* choose in `.env`.

| Role | How to sign in | Demo value |
|---|---|---|
| **Recruiter / hiring team** | Open `http://localhost:3000` and enter the access token | Set `RECRUITER_TOKEN=demo-recruiter-token` in `.env` (any string works; use a strong one anywhere real) |
| **Candidate** | No login. Open the interview link the recruiter published, enter any name and email | Run `python -m scripts.seed_demo` to publish a demo interview and print its link |

Walk-through: sign in as the recruiter, create or open an interview, copy its link into a **private window** (use headphones) as the candidate, finish the interview,
then return to the recruiter window and open the candidate once its status reads *Ready to review*. A competency is scored only after about 45 seconds of speech on it.
(The `users` table's `admin / recruiter / reviewer` roles are reserved for a future per-user login; see [limitations](#assumptions-and-known-limitations).)

## API documentation

Base URL `http://localhost:8000`. JSON in, JSON out. Errors are `{"error": "<code>", "message": "<human text>"}` with a meaningful HTTP status
(`401` bad token, `403` closed/completed, `404` not found, `409` conflict, `422` invalid, `429` rate limited).
FastAPI also serves an interactive explorer at `/docs`.

### Hiring team: header `Authorization: Bearer <RECRUITER_TOKEN>`

| Method and path | Body / query | Returns |
|---|---|---|
| `GET /api/me` | - | `{ok: true}` (token check) |
| `POST /api/interviews/draft` | `{title, jd, duration_min (10-60), criteria: [{label, weight}] (2-6)}` | `{source: "llm"\|"template", definition, plan}` drafted questions |
| `POST /api/interviews/preview` | an interview definition | `{definition, plan}` validation + time-fit warnings |
| `POST /api/interviews` | `{title, jd, duration_min, competencies: [{label, weight, questions[], expected_points[]}]}` | `{id, rubric_version, plan, share_url}` |
| `GET /api/interviews` | - | `{interviews: [...]}` with started/completed/undecided counts |
| `GET /api/interviews/{id}` | - | detail, `share_url`, candidates with status and suggestion |
| `POST /api/interviews/{id}/accepting` | `{accepting: bool}` | open or close the link |
| `GET /api/sessions/{sid}/review` | - | transcript, report (scores, verified quotes, flags), consent, quality, decision |
| `POST /api/sessions/{sid}/decision` | `{decision: "advance"\|"reject"\|"hold", note}` | records the decision (audit-logged) |
| `POST /api/sessions/{sid}/allow-retry` | - | let a candidate start over (only for unfinished interviews) |
| `POST /api/sessions/{sid}/reevaluate` | - | requeue a dead-lettered evaluation |
| `GET /api/metrics/quality?days=7` | - | latency p50/p95, completion rate, disconnects, ratings |

### Candidate: no login

| Method and path | Body / headers | Returns |
|---|---|---|
| `GET /api/join/{token}` | - | `{title, duration_min, accepting, disclosure: {version, text}}` |
| `POST /api/join/{token}/start` | `{name, email, consent, disclosure_version}` | `{session_id, resume_token}`, or `{declined: true}` if `consent` is false. One attempt per email per interview (`409 already_started`) |
| `POST /api/sessions/{sid}/ticket` | header `X-Resume-Token` | `{session_id, ticket}` single-use WebSocket ticket, valid 30 s; `403` if completed/closed |
| `POST /api/sessions/{sid}/feedback` | `{rating (1-5), comment}` + `X-Resume-Token` | `{ok: true}`; `409 duplicate` if already sent |

### Operations

| Path | Auth | Returns |
|---|---|---|
| `GET /healthz` | none | liveness + DB check |
| `GET /readyz` | none | `200` only if DB, gateway and provider key are ready, else `503` with the failing check |
| `GET /metrics` | recruiter bearer | Prometheus text (`vi_turn_latency_seconds`, `vi_ws_connections`, `vi_event_loop_lag_seconds`, ...), see [`docs/OPERATIONS.md`](docs/OPERATIONS.md) |

### Live conversation: WebSocket `/ws/sessions/{sid}?ticket=<ticket>`

Browser to server: first a JSON `{"type":"hello","resume_after_seq":N,"sample_rate":16000}`, then **binary** PCM16 mono 16 kHz frames of 1024 bytes,
plus JSON `heartbeat`, `playback_position` and `barge_in`. Server to browser: `ready` (includes `duration_s`, `time_used_ms`, `resumed`), `replay` (missed events),
`event`, `caption`, `agent_state`, `playback_flush`, `heartbeat_ack`, `session_taken_over`, `session_completed`, `error`, and **binary** agent audio.
Close codes: `1000` interview over, `4001` taken over / retry, `4002` stale lease (retry with a new ticket), `4400` bad request, `4429` rate limited.
Full contract: [`docs/PROTOCOL.md`](docs/PROTOCOL.md).

Example (PowerShell):
```powershell
$h = @{ Authorization = "Bearer demo-recruiter-token" }
Invoke-RestMethod http://localhost:8000/api/interviews -Headers $h
Invoke-RestMethod http://localhost:8000/readyz
```

## Assumptions and known limitations

**Assumptions**
- One organisation per deployment; the schema carries `org_id` everywhere so multi-tenancy is a policy change, not a data migration.
- Candidates have a modern desktop or mobile browser with a working microphone, and ideally headphones.
- English interview content (the speech provider supports more; prompts and the AI disclosure text are English).
- Interviews are about 10-60 minutes with 2-6 competencies; answers are spoken in sentences, not one word.
- A deployment can reach Gnani, Groq (and optionally Gemini) over the internet.

**Known limitations (read before real use)**
- **Not verified with real services.** Automated checks used a simulated voice provider and LLM. Real Gnani speech quality and latency, real LLM judgement, real microphones/speakers across browsers, and the Docker images have **not** been tested. `docs/DEMO.md` section 4 is the checklist to close that gap.
- **No per-user authentication.** Hiring-team access is one shared token; anyone holding it sees every interview. Put SSO in front before wider use.
- **Audio is not stored**, only transcripts and the event log. Disputes cannot be settled from a recording.
- **Audio quality is not proven on real hardware.** Crackling and dropouts in the interviewer's voice were traced to the playback resampler overrunning the browser's audio deadline (about 11 ms per 200 ms of speech, now about 0.7 ms) and to odd-sized network chunks; both are fixed and unit-tested, but real speakers and headphones have not been re-tested. Without headphones, the interviewer's voice can still leak into the microphone and trigger the interrupt logic. The 1.5 s barge-in resume, the 20 s segment timeout (after it the platform forces the speech recogniser to finalise, so a long answer is no longer discarded as "I didn't hear you") and the voice-activity thresholds are untuned guesses. The interviewer is an original illustration, not a photoreal person: the voice provider exposes no viseme or avatar events, so the mouth follows the playback loudness, not individual sounds. To use a photo you are licensed to use, drop `portrait.jpg` into `apps/web/public/interviewer/` (see the README there). If the Gemini key is rejected and `EVAL_PROVIDER=auto`, evaluation falls back to Groq.
- **Scale:** 10,000+ concurrent interviews is a designed-for target with a written plan ([`docs/SCALING.md`](docs/SCALING.md)), **not load-tested**. The tested figure is 25 concurrent interviews on a 2-core machine with a fake provider. The real ceiling is your speech provider's concurrent-stream limit.
- **Rate limits** are in memory per process: they stop a careless script, not a distributed attacker.
- **Question screening** for protected characteristics is a keyword safety net, not legal review. The evaluation is a decision aid and is not validated as a hiring assessment; check your local rules on automated interviewing and candidate consent.
- Interviews are online-only; there is no proctoring or identity verification.

## Repository layout

| Path | Contents |
|---|---|
| `apps/api/app/engine` | Interview runner and the deterministic `decide()` rules |
| `apps/api/app/gateway` | WebSocket gateway, leases, replay, metrics |
| `apps/api/app/voice`, `app/llm` | Gnani adapters; Groq judge; Gemini/Groq evaluators |
| `apps/api/app/evaluation` | Transcript to evidence to verified quotes to report |
| `apps/api/app/product` | Recruiter and candidate APIs, consent, review, decisions |
| `apps/api/scripts` | `e2e_local.py` (full-stack run), `seed_demo.py`, provider checks |
| `apps/web` | Next.js app: `/` dashboard, `/new`, `/interviews/[id]`, `/report/[sid]`, `/i/[token]` (candidate) |
| `docs/` | `DEMO.md`, `OPERATIONS.md`, `SCALING.md`, `PROTOCOL.md`, `PROVIDER_FACTS.md`, `BLUEPRINT.md`, `ENGINEERING_RULES.md` |

Tests: `python -m pytest -q` in `apps/api` (set `TEST_DATABASE_URL` to a database whose name ends in `_test` to include the Postgres tests); `npm test` and `npm run typecheck` in `apps/web`.
