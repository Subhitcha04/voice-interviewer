# Engineering rules and pitfalls

Conventions this codebase relies on. Code comments refer to them as "rule N" / "pitfall N".

Owner: Subhitcha. Windows 11 + PowerShell. Python 3.12. Repo root `C:\cit\voice-interviewer`; API in `apps\api`; venv `apps\api\.venv`.

## Commands (always run from apps\api)
- Tests, no DB (the 22 DB tests skip; current counts are in docs/PROGRESS.md): `.\.venv\Scripts\python.exe -m pytest -q`
- Tests with Postgres: `docker compose up -d db` (repo root), then
  `$env:TEST_DATABASE_URL="postgresql://interviewer:interviewer@localhost:5432/interviewer_test"` and run pytest again.
  The DB name MUST end in `_test`: the fixture runs DROP SCHEMA public CASCADE and conftest refuses anything else.
- Never use bare `pip`/`python`: use `.\.venv\Scripts\python.exe -m pip ...` (bare pip installed into the global Python once).
- Provider key: `$env:GNANI_API_KEY`. Never print, log, commit or ask for it in chat.
- API: `.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000` then GET /healthz.


## Architecture
Modular FastAPI monolith (web + worker roles), Postgres 16 event store, Gnani STT/TTS over WebSocket.
- Per-session `seq` is allocated from `sessions.last_seq` in the same transaction as the event insert (gapless, idempotent).
- Session ownership = Postgres lease + fencing epoch, DB clock only. The same owner may re-acquire its live lease (bumps the epoch).
- Job queue = `FOR UPDATE SKIP LOCKED` + visibility timeout + dead-lettering.
- `decide()` is deterministic (rules R1-R8). The LLM returns a `TurnJudgment`; CODE picks the action. Never let LLM output choose actions.
- Adaptive hold window decides when an answer is finished (Gnani gives finals only, no partials).
- Evidence verifier: token match with original char offsets; a score is only valid if its quotes verify.

Module map:
- `app/engine/`: models, decide, hold_window, planner, spoken_text. Pure functions, no I/O. Keep them pure.
- `app/voice/`: `gnani.py` (GnaniSTTStream, GnaniTTS, stt_headers), `sentence_splitter.py`.
- `app/agent/guardrails.py`: leak filter and utterance checks. `app/evaluation/`: verifier, validation (reconcile, aggregate).
- `app/persistence/`: event_store, lease. `app/jobs/queue.py`. `app/db/schema.sql` (single idempotent file) + `migrate.py`.
- `app/tools/gnani_checkpoint.py`: provider checkpoint. Bug fixes only; do not extend.
- `tests/fake_gnani.py`: offline fake. It must mirror MEASURED behaviour in `docs/PROVIDER_FACTS.md`; update both together.

## Working rules
1. Plan first (Plan mode): list files, interfaces, tests, risks. Wait for approval before editing.
2. Tests first for every acceptance bullet. A test that cannot fail is worthless: for each safety-critical test, break the code on
   purpose, watch the test fail, restore. (This caught a surviving mutant and two vacuous assertions on Day 0.)
3. Provider behaviour comes from `docs/PROVIDER_FACTS.md` or a measurement. If unknown, write a small experiment; do not guess.
4. Inject a `Clock` into anything time-dependent so tests never sleep. DB clock for leases, `time.monotonic()` elsewhere.
5. Every asyncio task has an owner that cancels and awaits it; every socket is closed in `finally`. Tests assert no leaked tasks.
6. Pydantic at boundaries, type hints everywhere, modules under ~300 lines, no unrelated refactors.
7. Transcripts are personal data: never log answer text above DEBUG; never log keys or tokens.
8. Definition of done: full suite green with AND without the DB, new tests for every behaviour, `docs/PROGRESS.md` updated, one commit
   `slice SN: summary`. Say plainly what you did NOT verify (anything needing a real mic, a real provider or a browser).
9. Quote file paths with backslashes for the user; code itself uses `pathlib`.

## Pitfalls already paid for (do not repeat)
1. `(time.monotonic(), await x)` stamps BEFORE the await. Assign the awaited value first, then stamp.
2. Gnani TTS sends TWO `complete` per request (first has data and no request_id; the trailer has request_id). Stopping at the first
   leaves the trailer in the buffer and the next request reads it: one response behind, silently. `GnaniTTS.synth` handles it.
3. TTS `container` must be `"raw"` (default wav puts a RIFF header in chunk 1). `start.request_id` is per connection, not per request.
4. STT: config is HTTP headers at connect; frames are exactly 1024 bytes every 32 ms; finals only; no confidence; no `processing`
   message was ever seen; `commit` yields a final with `cut_reason=flush` and VAD restarts.
5. Closing the TTS socket is the only cancel. Reopen costs 300 ms typical, 1050 ms seen: keep a warm spare.
6. Synthetic TTS->STT loopback has unnaturally regular pauses. Do not tune thresholds from it; tune with a human voice.
7. Do not claim something is verified unless you ran it.
