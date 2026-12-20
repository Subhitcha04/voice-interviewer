# Provider validation (Day-1 Gnani checkpoint)

- Run: 2026-12-18 13:23 UTC  |  host: Subhitcha  |  python 3.12.9  |  websockets 17.4
- STT `wss://api.vachana.ai/stt/v3/stream`  |  TTS `wss://api.vachana.ai/api/v1/tts`  |  voice `Shivani`  |  lang `en-IN`  |  x-min-silence-ms `600`  |  pace `1.0`
- Accuracy is NOT measured here (clean synthetic loopback).

**DIAGNOSTIC RUN, no go/no-go verdict.** Read rows D1-D5.

| ID | Test | Result | Measured | Threshold | Note |
|---|---|---|---|---|---|
| D1 | fresh socket per request, 6 distinct sentences | **INFO** | 0:39ch/120320B/188ms 1:39ch/115200B/94ms 2:34ch/87040B/109ms 3:34ch/97280B/141ms 4:34ch/97280B/140ms 5:41ch/92160B/109ms |  |  |
| D2 | ONE socket, 6 distinct sentences back-to-back | **INFO** | 0:50ch/148480B/125ms 1:0ch/0B/-1ms 2:36ch/117760B/187ms 3:0ch/0B/-1ms 4:30ch/92160B/94ms 5:0ch/0B/-1ms |  | first empty response shape: [{'type': 'complete', 'keys': ['message', 'request_id', 'type'], 'data_keys': [], 'audio_len': 0, 'is_final': None}] |
| D3 | ONE socket, the SAME sentence x4 | **INFO** | 0:54ch/158720B/140ms 1:0ch/0B/-1ms 2:53ch/163840B/94ms 3:0ch/0B/-1ms |  | first empty response shape: [{'type': 'complete', 'keys': ['message', 'request_id', 'type'], 'data_keys': [], 'audio_len': 0, 'is_final': None}] |
| D4 | ONE socket, 6 distinct sentences with a pause between | **INFO** | 0:50ch/133120B/110ms 1:0ch/0B/-1ms 2:38ch/115200B/16ms 3:0ch/0B/-1ms 4:28ch/76800B/0ms 5:0ch/0B/-1ms |  | first empty response shape: [{'type': 'complete', 'keys': ['message', 'request_id', 'type'], 'data_keys': [], 'audio_len': 0, 'is_final': None}] |
| D5 | ONE socket, 4 requests, drain 1.5 s after each, log every message | **INFO** | r0:start[1a12e2] \| r0:audio..................................................... \| r0:complete[None] \| r0:complete[1a12e2] \| r1:start[1a12e2] \| r1:audio......................................... \| r1:complete[None] \| r1:complete[1a12e2] \| r2:start[1a12e2] \| r2:audio................................ \| r2:complete[None] \| r2:complete[1a12e2] \| r3:start[1a12e2] \| r3:audio............................... \| r3:complete[None] \| r3:complete[1a12e2] |  | Each dot = one audio chunk. Two complete[...] lines in one r<i> group (or a complete with a different id after audio) = stray extra message. |
| D0 | How to read D1-D4 | **INFO** | index:chunks/bytes/first-chunk-ms |  | D1 ok + D2 bad = socket-reuse problem. D3 bad = same-text caching. D4 ok but D2 bad = burst throttling. All bad = voice/language/account issue (try another --voice). |
