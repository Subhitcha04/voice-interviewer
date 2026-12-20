# Progress (update at the end of every slice; keep under 60 lines, newest first)

## 21 Dec 2026: S7 product + S8 operations done (single hand-off build)
- Product: recruiter flow (criteria -> drafted questions -> edit -> publish -> share link; dashboard; per-interview candidate list; report with quotes linked to
  transcript lines, confidence, flags, advance/hold/reject + note + audit log; allow retry; retry failed evaluation). Candidate flow (details -> AI disclosure + explicit
  consent, decline path, mic check, live call with orb/captions/timer/network banner, thank-you + feedback). Consent row stored with notice version + hashed IP; no ticket without it.
- Engine: spoken intro (AI disclosure) before question 1; resume preface "Welcome back..."; lexical coverage merge (the real S5 run had addressed_points=[] on every turn);
  clean disconnect now RELEASES the lease so any pod resumes at once (old design blocked 60 s). Gemini default model replaced (2.0-flash was shut down); startup model
  discovery; Groq evaluator fallback.
- Ops: /healthz /readyz /metrics (Prometheus), per-interview quality numbers from the event log, worker + sweeper + dead-letter retry, rate limits, .env loader,
  Dockerfiles + compose `full` profile (Dockerfiles NOT built: no Docker daemon in the build sandbox).
- Tests: pytest 358 pass WITH Postgres, 320 pass / 38 skip without; vitest 94; tsc + next build clean.
  `scripts/e2e_local.py` (real app + fake Gnani + fake LLM): happy path, 25 concurrent, reconnect, takeover and redeploy drills all PASS.
  Real headless Chrome with a fake mic walked the whole candidate UI and recruiter UI (AudioWorklets included).
- NOT verified: real Gnani/Groq/Gemini, real microphones and speakers, latency with real services, load beyond 25 sessions, Docker images.
  Still open from S5: first words inaudible on wired headphones (cause unknown); 1.5 s barge-in resume, 30 s segment timeout and VAD thresholds are guesses.

## 20 Dec 2026: S5 LLM adapters done
- Tests: 235 pass / 23 skip WITHOUT the DB; 258 pass WITH Postgres (+42 llm tests, +4 runner prompt-stamp). compileall clean.
- `app/llm/base.py`: PromptBundle (version header + sha256 hash; {{var}} render that leaves JSON braces alone), extract_json (first balanced object,
  tolerates fences/prose), wrap_as_data (random per-call sentinel delimiter so an answer/transcript can't close its own data tag to break out),
  post_json -> typed LlmTimeout/RateLimited/BadResponse. `groq_turn.GroqTurnJudge` (LlmTurnPort): JSON mode, temp0, out<=300, 2.5s budget via INJECTED
  clock; invalid->1 repair (same model); fast(<1s) 5xx/transport or 429(backoff)->1 fallback-model retry; else None (runner templates NEXT).
  `gemini_eval.GeminiEvaluator`: extract_evidence (temp0, 6+6 cap, out<=1200) + score (A/B ordering, REJECTS a score citing an unknown evidence id,
  never sees the raw transcript); malformed->1 repair->None. Prompts `app/prompts/{turn_analyst,eval_extract,eval_score}.md` are versioned.
- runner stamps prompt_version+prompt_hash onto every AGENT_DECISION via getattr (S2 fakes + byte-identical replay fixture unchanged). config.py:
  GROQ_*/GEMINI_* keys (never logged; only in headers). `dev_gateway.py --llm groq` wires the real adapter (lifespan closes its httpx client).
- 8 safety-critical mutations hand-checked. Subagent review fixed the real finding: tag-breakout -> random sentinel (+ dev client leak, already closed).
- MEASURED on the owner's Groq key (scripts/groq_check.py): llama-3.x -> 404 model_not_found (my defaults were wrong, every turn was LLM_FAILED);
  openai/gpt-oss-20b (main) + gpt-oss-120b (fallback) work: ~0.5-0.8 s/turn. gpt-oss are reasoning models: max_tokens 300 gave 400 json_validate_failed,
  so they get reasoning_effort=low + 1024 tokens. Dev gateway now has 5 questions (DEV_CONFIG) + GET /dev/sessions, /dev/events/{sid}.
- NOT verified: Gemini endpoint + model name (gemini-2.0-flash is an unchecked default); a full real interview on gpt-oss; budgets under load.
  DEFERRED: 9.9 rolling summary + 9.11 hard 3k input-token cap (only history is capped, to 4 turns).
- GATE S5 follow-ups (web + dev gateway, from the owner's real run): jitter prebuffer 250 ms (max wait 400) in PlaybackRing; barge-in hold resumes only after
  the candidate has been quiet 1.5 s; VAD needs 8 frames (256 ms) while the agent is audible; agent line/caption shown at first audible sample (playback_started);
  end screen (app/ThankYou.tsx: 5-star rating + comment -> POST /dev/feedback, once per session, only after SESSION_COMPLETED); /dev/ticket 403 for a completed
  session; browser lock in localStorage (lib/realtime/completion.ts: bypassable by clearing site data, real guard = single-use invite, S7); client waits for the
  audio queue to drain (max 8 s) before releasing the AudioContext so the closing sentence is not cut. vitest 79, pytest 256 pass / 23 skip (no DB).
  NOT verified: any of the audio/caption/end-screen behaviour on a real mic, speaker or browser; pytest WITH Postgres not re-run for these dev-script-only changes.
  OPEN: runner sends reprompt_unclear for a lone 'So.' while the candidate is already speaking again; camera/tab-switch/audio-quality checks (own slice).
- OPEN (S4/S5 audio, owner decided to move on): on a real run with wired headphones the START of every agent line is not heard (log shows full played_ms;
  Gnani WAVs from scripts/tts_listen.py are complete; server only flushes on barge-in). Cause NOT found. Untested hypothesis: output waking from silence;
  planned experiment = inaudible keep-alive noise in the playback worklet with ?keepalive=0 A/B switch, else measure real output.
- NEXT: S6 (evaluation worker). GATE S5 (owner): set GROQ_API_KEY, run dev_gateway --provider gnani --llm groq, hold a 5-min interview, export the log.

## 20 Dec 2026: S4 browser audio + bare page done
- Tests: 190 pass / 23 skip WITHOUT the DB; 213 pass WITH Postgres (+5 test_dev_gateway). vitest 49 pass (`npm test` in apps\web), `npm run typecheck` + `next build` clean.
- `apps/web` (Next 16, TS, vitest, esbuild bundles the worklets to public/worklets/, gitignored, built by predev/prebuild): pure DSP in lib/audio
  (resampler = streaming windowed-sinc, framer = exact 1024 B, vad = energy+hysteresis, ring-buffer = device-rate queue, played_ms, O(1) flush);
  lib/realtime (seq-buffer + admit, backoff/closeAction per PROTOCOL.md, reducer, barge-guard, rtc-client glue); app/page.tsx bare page.
- `apps/api/scripts/dev_gateway.py`: gateway + MemoryBackend + stub LLM + `GET /dev/ticket` (stands in for S7 ws-ticket) + CORS. DEV ONLY.
  `--provider fake|gnani`, `--port`, `--web-origin`. Ports 3000 and 8000 were TAKEN on this machine (Docker flowise / nectar-pulse): use 3100/8010, see MANUAL_TESTS.md.
- Decision: local VAD barge-in is a HOLD (pause + advisory barge_in); audio is discarded only on the server's playback_flush; if no flush within 1.5 s
  playback resumes (false trigger), and re-pauses while the user is still talking. 1.5 s is a GUESS; VAD thresholds are untuned constants.
- 18 safety-critical tests mutation-checked (2 survivors found and fixed with tests: stale resampler tail after flush; paused ring after flush).
- Subagent review fixed: paused ring never resumed after flush; mic/context/timers leaked on fail/done/stop-during-start; gaps skipped (lastSeq
  now driven only by SeqBuffer, a gap reconnects); no unmount cleanup / double Start. NOT fixed (low): stale `pos` report can set audible for <=100 ms.
- NOT verified: real mic, speakers, Chrome AEC, AudioWorklet timing on a device, real Gnani voice, reconnect in a browser, tab hidden, device change,
  VAD sensitivity, the 15-min session. Loaded the built page in Chrome (no mic): renders, no console errors. One flaky run of
  test_gateway_http handshake seen once in the full suite (passed on 5+ reruns): watch it.
- NEXT: S5 (LLM adapters). GATE S4 (owner): spoken conversation + mid-sentence interruption in Chrome, checklist in docs/MANUAL_TESTS.md.

## 20 Dec 2026: S3 voice gateway done
- Tests: 185 pass / 23 skip WITHOUT the DB; 208 pass WITH Postgres (+70: test_gateway*, gateway_fakes). `docs/PROTOCOL.md` is the contract for S4.
- `app/gateway/`: protocol.py (pydantic msgs, close codes, HMAC token), outbox.py (bounded; drop-oldest ONLY captions; overflow -> 4429),
  adapters.py (SttAdapter, TtsAdapter, GnaniVoice, RealClock(speed)), backends.py (PgBackend + MemoryBackend, ONE contract test for both),
  deps.py, ws.py (Connection owns + cancels every task). Lease acquire/renew every 5s, loss -> 4001, newest connection kicks the old (session_taken_over).
  Disconnect/idle(15s)/malformed/slow -> runner pauses and the pause is DURABLE (gateway writes it itself if the runner is mid-LLM); lease held 60s.
- Decisions: malformed frame => close 4400 (user). HMAC token not one-time (stateless, 30s). Client barge_in is advisory telemetry only. TtsAdapter
  synthesises a whole utterance before returning durations (streams chunks to the client as they arrive): played_ms can under-report (safe side).
- 11 safety-critical tests mutation-checked (2 survivors found and fixed by adding tests). Subagent review: fixed lost final control msg on cancel,
  >123-byte close reason, RecursionError/NaN in JSON, undurable pause during slow LLM, kick during handshake, unbounded teardown waits.
- GATE script: `.\.venv\Scripts\python.exe -m scripts.s3_wav_roundtrip --wav in.wav --out reply.wav [--provider gnani]` (ran offline with --tone only).
- KNOWN: ws.py is 356 lines (> ~300). `app.state.gateway` is NOT wired in main.py (needs S5 LLM + S7 config loader): endpoint answers 4503 until then.
- S2 BUG FIXED after S3: `segment_timeout_ms` 4s -> 30s (final comes after speech END + 600ms; 4s reprompted any answer > ~3.4s). Regression test added;
  mutation-checked. The 30s is a guess at the longest continuous utterance: tune with a human voice.
- NOT verified: real mic/browser/Gnani, real uvicorn max-message-size, runner on a real clock beyond speed-compressed tests, rotate() at 14:00 (no caller yet).
- NEXT: S4 (browser audio + bare page). GATE S3: owner runs the WAV script with --provider gnani and listens.

## 20 Dec 2026: S2 session runner done
- Tests: 115 pass / 22 skip no-DB; 137 with Postgres. `app/engine/ports.py` (the 4 seams) + `runner.py` InterviewRunner: blueprint §10 FSM as ONE
  coroutine, NO background tasks / wall clock; clock.now_ms()+stt.next_within(deadline) so a 5-min interview replays in ms, byte-identical. CODE picks
  every action via decide() (LLM only proposes); barge-in bumps generation_epoch + stores spoken_text (HEARD only); fenced Store.append per transition;
  StaleLease stops writes; SttUnavailable -> CONNECTION_LOST+PAUSED; rebuild_state() folds the log into the resume row. tests/fakes.py = virtual-clock doubles.
- 3 safety mutations hand-checked. Subagent review fixed 2 findings (NEXT_QUESTION persists coverage+current_question_id for mid-interview takeover;
  StaleLease racing a disconnect). KNOWN DEVIATION: runner.py 578 lines (> ~300), one cohesive FSM; split later. GATE S2 met (byte-identical replay fixture).

## 20 Dec 2026: S1 voice core done
- 101 pass / 22 skip no-DB; 123 with Postgres. `app/voice/`: Reframer (exact 1024-byte frames), SttSession (own audio clock, reconnect + ring replay,
  rotate), TtsPool (one active + warm spare, sync cancel <50ms). tests/fake_gnani.py got per-connection fault knobs. 6 safety tests mutation-checked.
- NOT verified: real Gnani reopen/spare timing, real 14:00 rotation, real 1001 cap, human-voice accuracy. GATE S1 (owner): 60s 10-sentence/2-cancel real-Gnani run.
- (S0 baseline + Day-0 checkpoint history trimmed; see git log "baseline: day0" and PROVIDER_FACTS.md for the provider GO-WITH-RISK verdict.)
