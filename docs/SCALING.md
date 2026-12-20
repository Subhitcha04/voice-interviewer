# Scaling to 10,000+ concurrent interviews

Honest summary: the architecture is built so that adding machines adds capacity, and the parts that cannot be added to are
identified below. **No load test at that size has been run**; the numbers are an engineering estimate to plan from, and the one
thing that decides the ceiling (your voice provider's concurrency limit) is unknown until you ask them.

## Why it scales out

- **Pods are stateless.** The truth about an interview is an append-only event log in Postgres plus a lease row. A pod holds
  only in-memory working state it can rebuild by replaying the log. So any pod can serve any session, and a deploy, a crash or
  an autoscale event does not lose or corrupt an interview.
- **No sticky sessions needed.** A session is owned by whichever pod holds its lease. A second connection to the same session
  (refresh, second tab, other pod) gets a *higher fencing epoch*; the old owner's writes are rejected, so two pods can never both
  drive one interview.
- **Live path and slow path are separate.** Evaluation runs from a queue (`jobs`), can be scaled independently (`APP_ROLE=worker`), and
  is idempotent. A burst of finished interviews makes reports arrive later; it never slows a live conversation.
- **Decisions are deterministic.** The LLM only returns a structured judgement of the last answer; code picks the next action.
  That keeps latency bounded, makes behaviour reproducible from the log, and lets you replay any interview offline.

## The arithmetic (estimate, to be replaced by measurements)

Per interview, at any moment: 1 browser WebSocket to a pod, 1 speech-to-text WebSocket to the provider, and a text-to-speech
connection while the agent talks. Audio is 16 kHz 16-bit mono = 32 KB/s each way.

| At 10,000 concurrent | Roughly |
|---|---|
| Browser sockets | 10,000 |
| Provider STT sockets | 10,000 (**needs a provider plan that allows it**) |
| Candidate audio in | ~320 MB/s (~2.6 Gbit/s) spread over all pods |
| Agent audio out | ~40% of that (the agent talks less than the candidate) |
| DB event appends | ~100 events per 25-minute interview -> ~700/s average |
| DB lease renewals | one per session every 5 s (default) -> 2,000/s; at `LEASE_RENEW_S=10`, `LEASE_TTL_S=30` -> 1,000/s |
| LLM judge calls | one per answer -> ~7 per second |
| Evaluation jobs | one per finished interview (~7/min at 25-min interviews) x (2 competencies x 3 LLM calls) |

- **Pods.** Per-pod capacity is *not measured*. On the 2-core sandbox, 25 concurrent fake interviews kept the event loop under
  100 ms lag 100% of the time with turn latency at ~80 ms of plumbing. Real capacity depends on audio resampling and provider
  latency. Plan 100-200 sessions per 1 vCPU pod, **measure `vi_event_loop_lag_seconds`**, and set the HPA on it
  (scale out above ~50 ms p95). 10,000 sessions therefore means on the order of 50-100 small pods.
- **Postgres.** ~1,000-3,000 small writes/s is comfortable on a managed primary with a few vCPUs; the event log is append-only
  and each session writes only its own rows, so there is no hot row across sessions. Put **PgBouncer** (transaction mode is
  safe: the app uses short transactions and advisory locks only at startup) between pods and the database, because 100 pods x a
  pool of 10 would otherwise exhaust connections.
- **The ceiling you cannot engineer around** is the voice provider's concurrent-stream limit and per-account rate limits.
  `python -m app.tools.gnani_checkpoint --probe-stt-concurrency N --probe-tts-concurrency N` finds a plan's real concurrency (it burns quota); ask the provider in writing for a number before promising
  10,000 to anyone. If it is lower, interviews must queue (a waiting room is a few hours of work on top of the lease model).

## What to change at each stage

| Stage | Change |
|---|---|
| 1 to 50 concurrent | One `all` pod + Postgres. What ships today. |
| 50 to 500 | `web` x N behind a WebSocket-capable load balancer (idle timeout > 60 s), `worker` x 2, managed Postgres. No code change. |
| 500 to 5,000 | PgBouncer; `LEASE_RENEW_S=10`, `LEASE_TTL_S=30`; HPA on event-loop lag; put the recruiter API on its own deployment so dashboards cannot compete with calls. |
| 5,000 to 10,000+ | Partition `conversation_events` by month (it is append-only and time-ordered, so this is a DDL change, not a code change); read replica for the dashboard and review queries; multi-region only if candidates are spread globally (latency to the provider matters more than to us). |

## Failure modes, and what happens (drilled with the fake provider)

| Failure | Behaviour |
|---|---|
| Pod killed mid-interview | Candidate reconnects within ~15 s, is welcomed back, question re-asked. **Drilled.** |
| Candidate refreshes or loses network | Same path, fresh ticket each retry, no lost answers. **Drilled.** |
| Second tab opened | The older tab is told it was taken over and stops; the interview continues in the new one. **Drilled.** |
| LLM judge slow or failing | 2.5 s budget, one retry on a fallback model, then a safe templated next step. The interview never hangs on an LLM. |
| Evaluation LLM failing | Job retried with backoff, then dead-lettered; recruiter sees "Evaluation failed" with a retry button and the full transcript. |
| Provider STT drops | Reconnect with the audio buffered meanwhile; the 15-minute provider cap is handled by a transparent reconnect. |
| Database failover | Pods lose their sessions for the length of the failover; candidates see "Reconnecting" and resume afterwards. Nothing acknowledged is lost. |
