# Voice gateway protocol (S3; read by S4)

`WS /ws/sessions/{session_id}?ticket={token}` implemented in `apps/api/app/gateway/` (messages in `protocol.py`).

## Auth
`ticket` is an HMAC-SHA256 signed token `v1.<b64url json {sid, exp}>.<b64url sig>`, bound to ONE session id, default life 30 s
(`WS_TOKEN_TTL_S`). It is not the provider key. Minted server-side (`mint_token`) by the future `GET /sessions/{id}/ws-ticket`
(S7); get a fresh ticket for every (re)connect. It is stateless, so it is NOT one-time: it is valid until `exp`. It travels in the
query string, so keep it out of access logs. Failure -> close **4002**.

## Handshake
1. Client connects, then sends text `{"type":"hello","resume_after_seq":N,"sample_rate":16000}` first. N = last server `seq` the client
   applied (0 = full replay). Anything else first, or no hello within 10 s -> **4400** / **4408**.
2. Server stops any live older connection for the same session (it gets `session_taken_over` and 4001, even if it had not sent hello yet), then takes the lease (fencing epoch +1). The takeover happens when the NEW connection's hello arrives.
   Lease held by another live instance -> **4001**.
3. Server sends `{"type":"ready","session_id","lease_epoch","resumed":bool,"sample_rate":16000}`, then
   `{"type":"replay","events":[...]}` (one or more) with every persisted event with `seq > N`, then live traffic.
   If the session already completed: replay, `session_completed`, close 1000.
4. A resumed PAUSED session gets a `SESSION_RESUMED` event, then the agent re-asks the current question (S2 resumes at a question boundary).

## Client -> server
| Frame | Meaning |
|---|---|
| binary | PCM16 little-endian, 16 kHz, mono, any size 2..32768 bytes and an even count. The server re-frames to Gnani's 1024-byte frames. Audio has no header or frame_index: a new socket starts a new audio stream (the server's STT ring replays across provider drops, so the client must not resend). |
| `{"type":"heartbeat","client_ts":float,"last_seq":int}` | every 5 s; answered with `heartbeat_ack`. |
| `{"type":"barge_in","played_ms":int}` | ADVISORY telemetry ("I stopped playing at this point"). Never selects or cancels anything: the server decides barge-in from STT. Stop your own playback on `playback_flush` or when you decide locally. |
| `{"type":"playback_position","played_ms":int}` | advisory telemetry. |

Unknown `type`, extra keys, bad JSON, odd/empty/oversized audio, a second `hello`, text > 64 KiB -> close **4400** (no recovery by retrying the same frame).

## Server -> client
Binary = agent TTS, PCM16 16 kHz mono, in play order, always an even byte count. Text (all JSON with `type`):

| type | fields | notes |
|---|---|---|
| `ready` / `replay` | see Handshake | |
| `event` | `event:{session_id,seq,type,payload,generation_epoch}` | EVERY persisted event, sent only after the DB commit. Apply strictly `seq == last+1`; ignore `seq <= last`; on a gap reconnect with `resume_after_seq=last`. Types: SESSION_STARTED, AI_RESPONSE_STARTED/COMPLETED, INTERRUPTED, SPEECH_STARTED, TRANSCRIPT_FINAL, ANSWER_COMMITTED, AGENT_DECISION, NEXT_QUESTION, CONNECTION_LOST, SESSION_PAUSED, SESSION_RESUMED, SESSION_COMPLETED. |
| `caption` | `role: agent\|candidate, text, seq` | convenience copy of agent text / candidate finals. The ONLY droppable message (newest 20 kept). Rebuild the transcript from `event`s, not captions. |
| `agent_state` | `state: speaking\|listening\|paused\|completed` | |
| `playback_flush` | `generation_epoch` | drop all buffered agent audio now (barge-in). Audio after this message is the new utterance. |
| `heartbeat_ack` | `client_ts, server_ts` | RTT and clock offset. |
| `session_taken_over` | | another connection took over; do NOT auto-reconnect. |
| `session_completed` | `reason` | then close 1000. |
| `error` | `code, message` | then close 1011. Text is generic: no transcript content. |

## Close codes
1000 completed or client left · 1011 internal error · 4001 lease lost, taken over, or held elsewhere (taken over: do not reconnect;
lost/held elsewhere: reconnect with backoff 0.5, 1, 2, 4, 8 s ±20%) · 4002 bad/expired/foreign ticket (fetch a new one) ·
4400 malformed · 4408 no hello · 4409 idle (no frame of any kind for 15 s) · 4429 client too slow, reconnect and resume ·
4503 gateway not configured on this instance.

## Server behaviour you can rely on
- Close reasons are short fixed strings (<= 100 bytes). Disconnect for any reason (except lease loss) persists CONNECTION_LOST + SESSION_PAUSED before the socket closes, and the lease is
  held 60 s (the gateway writes the pause itself if the interview engine was mid-LLM-call and could not) so a reconnect to the same instance resumes at once (Scenario D). Nothing committed is lost.
- Backpressure: the server never blocks the interview on a slow client. Outbound queue is bounded; overflow of audio or events
  closes 4429 rather than dropping them. Inbound audio is bounded too (256 chunks). Frame-size caps are checked after a frame is received: configure the ASGI server's websocket max message size (uvicorn `--ws-max-size`) to about 64 KiB in deployment.
- Audio timing: TTS is streamed to you as it is synthesised (faster than real time): buffer it and play at 16 kHz.
  The runner's `played_ms` is measured from the end of synthesis, so it can under-report what you actually played;
  `spoken_text` therefore errs on the side of "heard less".
