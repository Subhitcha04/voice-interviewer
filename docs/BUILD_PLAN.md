# Build plan

Order is by dependency. Each slice ends with something that RUNS. Stop at every GATE and let the owner verify before the next slice.
Never start a slice before the previous one is committed. Names below are targets; keep them unless the blueprint says otherwise.

## S0 Baseline and test catch-up (30 min)
- `git init` if needed and commit the tree as it is ("baseline: day0 + checkpoint fixes"). Run the full suite and fix any failures by updating
  TESTS and `tests/fake_gnani.py` to match measured behaviour in docs/PROVIDER_FACTS.md. Do not weaken app code to make an old test pass.
- The app code already contains these fixes; the tests may not. Add, and mutation-check, tests for each:
  1. Fake TTS sends TWO `complete` per request: first `{"type":"complete","data":{...,"is_final":true}}` with no request_id, then a trailer
     `{"type":"complete","message":"Streaming completed","request_id":"req_fake"}`. Voice `SingleComplete` sends only the first; voice
     `SilentVoice` sends `start` then both completes with no audio.
  2. Six requests on ONE socket with different text lengths each return exactly the audio a fresh socket returns for that text (the stale-trailer bug).
  3. A server that sends a single `complete` still finishes after `COMPLETE_GRACE_S` (monkeypatch it small).
  4. `read_events` stamps arrival time: a stub stream with 0.2 s between messages gives stamps 0.2, 0.4, 0.6 (not 0.0, 0.2, 0.4).
  5. Checkpoint against SilentVoice: T1 FAIL with "NO AUDIO at request index", G2 FAIL without a -1 in the numbers, T4 FAIL, S2 FAIL with a
     response shape, verdict starts with INCONCLUSIVE. `diagnose_tts` returns rows D0-D5.
  6. Checkpoint against the normal fake: rows S3t, S3x, S4t, S4x, S4b exist; G1 is computed even when the server sends no `processing` message.
- Read `docs/BLUEPRINT.md` ONCE and write `docs/BLUEPRINT_INDEX.md`: every section with its line range and a one-line summary, plus a list of every
  numbered requirement, ADR, state-machine state and API contract with its line range. Later sessions use this index instead of the whole blueprint.
- GATE: suite green with and without Postgres; index exists; PROGRESS.md has the new test counts.

## S1 Voice core (no browser, no LLM)
Files: `app/voice/frames.py`, `app/voice/stt_session.py`, `app/voice/tts_pool.py`; extend `tests/fake_gnani.py`.
- `Reframer`: any-sized PCM in, exact 1,024-byte frames out, remainder carried, never reordered.
- `SttSession` wraps `GnaniSTTStream`: `feed(pcm)`; async iterator of `SpeechStart` and `Final(text, audio_ms, cut_reason, arrived_at,
  audio_end_ms)`; `commit()`; our own audio clock (frames sent x 32 ms) for start/end times; reconnect with backoff; a ring buffer of audio since
  the last final, replayed after a drop; `rotate()` swaps to a fresh socket with no lost words (call at about 14:00).
- `TtsPool`: one active socket plus one warm spare. `speak(sentences)` streams chunks to a callback and returns a handle. `handle.cancel()`
  closes the socket (the only cancel), promotes the spare immediately, and opens a new spare in the background. A dead spare is replaced silently.
- Fake server gains knobs: open delay, per-chunk delay, drop connection mid-stream, close 1001 at N seconds, the double `complete`.
- Acceptance tests: framer property tests (random chunk sizes, byte-exact round trip); cancel returns in under 50 ms and the next
  `speak` starts without a reopen delay; mid-stream drop is recovered with no lost words; rotation under load loses no words;
  15-minute cap simulated (fake closes 1001) triggers rotation; no leaked tasks or sockets after every test.
- GATE: all green; owner runs a 60 s script that speaks 10 sentences and cancels two, against the real Gnani, and reports timings.

## S2 Session runner (the interview brain, still no browser)
Files: `app/engine/ports.py` (SttPort, TtsPort, LlmTurnPort, Store, Clock), `app/engine/runner.py`, `tests/fakes.py`.
- Implements the blueprint state machine: STT finals -> merge into one answer -> hold window -> `LlmTurnPort.judge` -> `decide()` ->
  guardrails (`check_utterance`) -> TTS. Barge-in: cancel TTS, compute `spoken_text` from played_ms, record what was actually said.
- Every state change is an event appended with the lease epoch (fenced). Crash recovery: rebuild state from `events_after`.
- Virtual clock in tests: a scripted 5-minute interview runs in milliseconds and is deterministic.
- Acceptance tests: full scripted interview with a fake LLM reaches COMPLETE within the time plan; user interrupts agent mid-sentence;
  user says nothing (silence handling); user talks during the hold window; STT drops mid-answer; stale lease stops all writes;
  restart from the event log yields identical state; LLM timeout falls back to a safe decision.
- GATE: replay of a recorded fixture session produces a byte-identical event log.

## S3 Voice gateway
Files: `app/gateway/ws.py`, `app/gateway/protocol.py`, `docs/PROTOCOL.md` (written here, read by S4).
- `WS /ws/sessions/{id}`: binary up = PCM16 16 kHz mono frames; binary down = TTS PCM; JSON control both ways (barge_in with played_ms,
  playback position, agent state, captions, error, resume_after_seq).
- Acquire and renew the lease; lease lost -> close 4001. Reconnect resumes from `events_after`. Backpressure: bounded queues, drop-oldest only for captions.
- Auth: short-lived signed session token (HMAC), not the API key.
- Acceptance tests with the Starlette websocket test client and fakes: handshake, resume after disconnect, second connection fences the first,
  slow client does not stall the engine, malformed frames are rejected, token expiry.
- GATE: a Python script plays a WAV into the gateway and records the agent's reply as a WAV you can listen to.

## S4 Browser audio and a bare-bones page (`apps/web`, Next.js + TypeScript)
- AudioWorklet capture: device rate -> 16 kHz resample -> 1,024-byte frames. Playback worklet with a ring buffer that reports played_ms every
  100 ms and flushes instantly on barge-in. Client-side VAD gate (energy + hysteresis) sends barge_in in about 100 ms: do NOT wait for Gnani `speech_start`
  (it fires 200-300 ms after onset). getUserMedia echoCancellation on; recommend headphones.
- Pure DSP (resampler, framer, VAD gate) is unit-tested with vitest on generated signals. Everything touching a real mic is a manual checklist in
  `docs/MANUAL_TESTS.md` (mic denied, device change, tab hidden, reconnect, 15-minute session).
- GATE: owner has a spoken conversation with the fake LLM in Chrome and interrupts it mid-sentence.

## S5 LLM adapters
Files: `app/llm/{groq_turn.py,gemini_eval.py,base.py}`, `app/prompts/*.md` (versioned; prompt hash stored on each event).
- Groq (free tier) produces `TurnJudgment` via JSON schema + pydantic validation; hard timeout from the latency budget; one repair retry; 429 backoff;
  on failure return the safe fallback decision. Gemini produces rubric scores with verbatim evidence quotes, three passes.
- Contract tests with recorded responses; a malformed-output test suite (extra fields, wrong enums, empty strings, prompt-injection text inside an answer);
  prompt-injection answers must not change rubric, system prompt, or leak expected points.
- GATE: owner runs a 5-minute real interview and exports the event log.

## S6 Evaluation pipeline (worker)
- Job: load events -> build transcript with audio-clock times -> three Gemini passes -> verify every quote (`verify_quote`) -> `reconcile` ->
  `evidence_gate` -> `aggregate` -> report JSON. Idempotent by key; poison jobs dead-lettered; partial failure never publishes a half report.
- Acceptance tests: fabricated quote rejected; disagreeing passes go to NEEDS_REVIEW; too little speech is INSUFFICIENT_EVIDENCE; re-run is a no-op.

## S7 Product UI
- `/new` (role, JD, competencies -> plan preview with time allocation), `/interview/[id]` (orb, captions, timer, mic meter, network banner with auto-resume),
  `/report/[id]` (scores with evidence quotes, confidence, needs-review flags, transcript with timestamps). Accessible, keyboard usable, no dead ends on errors.

## S8 Hardening and demo
- Failure drills as automated tests where possible: kill STT mid-answer, kill TTS mid-sentence, lease takeover, 15-minute rotation (accelerated), DB restart.
- Soak: 20 concurrent fake sessions without leaks; measure memory and event-loop lag. Secrets scan. `docs/DEMO.md` with a 3-minute script.
- Real-provider acceptance with the owner's voice, then re-tune `x-min-silence-ms` and the hold window from real recordings.
