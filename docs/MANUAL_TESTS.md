# Manual tests (anything that needs a real mic, speakers, browser or provider)

Nothing here is covered by automation. Tick it off by hand and note the date and the Chrome version.

## Run it
1. Terminal A, `apps\api`: `.\.venv\Scripts\python.exe -m scripts.dev_gateway` (offline fake voice: plumbing only)
   or `$env:GNANI_API_KEY="..."; .\.venv\Scripts\python.exe -m scripts.dev_gateway --provider gnani` (real voice).
2. Terminal B, `apps\web`: `npm install` once, then `npm run dev` and open http://localhost:3000.
3. Ports busy? (Docker/WSL relays held 3000 and something held 8000 on the dev machine on 20 Dec 2026.)
   Use `--port 8010 --web-origin http://localhost:3100` for the gateway, `$env:NEXT_PUBLIC_API_URL="http://localhost:8010"; npm run dev -- -p 3100`
   for the page. `NEXT_PUBLIC_*` is read when the page is built or started, so restart the page after changing it.
4. Use headphones. Unit tests: `npm test` and `npm run typecheck` in `apps\web`.

## S4 GATE: spoken conversation + interruption (real Gnani)
- [ ] Press Start, allow the mic. Agent asks question 1 aloud; captions match what you hear.
- [ ] Answer in a normal voice. Your words appear on the right; the agent reacts and asks question 2.
- [ ] While the agent is mid-sentence, talk over it: audio stops within about 0.2 s (that is the local hold).
- [ ] Within about 1 s the server confirms: the agent line is cut to what you heard and ends with a dash.
- [ ] Cough, or say only "mm-hm" while it speaks: it pauses, then RESUMES by itself after about 1.5 s (false-trigger path).
- [ ] Speak quietly, then loudly: does the green mic-level bar flip when you start talking? Note the VAD constants that felt wrong
      (`lib/audio/vad.ts` DEFAULT_VAD); they were never tuned on a human voice.
- [ ] Without headphones: does the agent's own voice trigger a barge-in? (expected: sometimes; write down how often)

## Browser and device cases
- [ ] Mic denied: page shows "Microphone blocked", Start works again after allowing it.
- [ ] Unplug or switch the mic mid-interview: page goes to `failed` with "microphone lost", no crash.
- [ ] Switch to another tab for 60 s and back: audio still flows; no stuck "paused".
- [ ] Reconnect: stop the dev gateway for 5 s and restart it. Badge goes amber, then back to live. (Memory backend: a restarted gateway forgets the session, so expect a new interview.)
- [ ] Open a second tab on the same session (not possible from this page yet): deferred to S7.
- [ ] Refresh the page: starts a NEW session in S4 (resume-by-link is S7).
- [ ] 15-minute session: no drift or glitches, memory flat in DevTools, the 14:00 STT rotation (not wired yet) is S8.
- [ ] Chrome only. Safari/Firefox untested (AudioWorklet + getUserMedia constraints differ).

## Known limits to remember while testing
- The WS frame-size caps are checked after receipt; run uvicorn with `--ws-max-size 65536` in any real deployment.
- Played-ms is measured on the audio thread but TTS arrives faster than real time; the server's own played_ms under-reports.
