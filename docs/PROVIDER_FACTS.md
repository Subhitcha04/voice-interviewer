# Provider facts (Gnani / vachana.ai). Docs checked 18 Dec 2026, measured 20 Dec 2026 from the owner's network (Coimbatore, India).

## Documented
- STT `wss://api.vachana.ai/stt/v3/stream`. All config is HTTP headers on the upgrade request: `x-api-key-id`, `language_code`, `model`,
  `format`, `x-sample-rate`, `x-min-silence-ms`, `x-min-speech-ms`, `x-idle-timeout-sec`, `x-api-request-id`.
- Audio: 16 kHz mono PCM16, frames of exactly 1,024 bytes at a 32 ms cadence. `commit` forces transcription.
- 15-minute session cap: server sends an error, then closes 1001. Rotate at about 14:00, during agent speech.
- `update_settings` cannot change `keyterms` or `previous_text`; set them at connect. The `keyterms` header encoding is undocumented (unverified).
- Transcript fields: text, audio_duration_ms, segment_id, segment_index, latency, utterance_id, is_final, cut_reason, prefetched,
  detected_language_code, timestamp. No confidence, no absolute word times: keep our own audio clock (frames sent x 32 ms).
- TTS `wss://api.vachana.ai/api/v1/tts`, header `X-API-Key-ID`. Request JSON: text, voice, model `timbre-v3.0`, language,
  audio_config with `container: "raw"`. Messages: start, audio (data.audio base64, chunk_index, is_final), complete, error.
- One request at a time per socket. No cancel message exists: closing the socket is the cancel. 20 concurrent TTS connections (plan dependent).

## Measured (voice Shivani, en-IN, 16 kHz; synthetic loopback; n is small, treat as orders of magnitude)
| Item | Result |
|---|---|
| TTS first audio chunk | p50 94-125 ms, p95 125-188 ms, max 297 ms |
| TTS socket open (TLS + WS) | 296-391 ms |
| TTS reopen after closing mid-stream | p95 313 ms in one run, 1047 ms in another -> warm spare is mandatory |
| TTS 20 sequential requests on one socket | 20/20 OK once the double `complete` is handled |
| STT connect | 281-375 ms |
| STT `speech_start` after true speech onset | 206-254 ms typical, p95 297-313 ms (n=5) |
| End of speech -> final transcript, x-min-silence-ms 600 | p50 907 ms, p95 1000 ms (server `latency` field 795-901) |
| End of speech -> final transcript, x-min-silence-ms 350 | p50 500 ms, p95 640 ms (server `latency` 325-597) |
| `commit` mid-speech | final in 250-297 ms, `cut_reason=flush`, full text so far, then a new `speech_start` as VAD restarts |
| Final text | words correct, punctuation varies (trailing period often dropped): match on tokens, never on punctuation |

Silence window trade-off: at 350 ms a two-sentence answer was split into two finals at the sentence pause (6 finals for 5 utterances).
At 600 ms it was not. Default is 600 and configurable; the hold window must merge multiple finals into one answer either way.

## Not yet measured (do not assume)
TTS and STT concurrency limits (T5, S8); 15-minute rotation (S5); `keyterms` header encoding; accuracy on Indian-accent human speech
and real microphones; behaviour after a long idle socket (does the warm spare survive 60 s?); Tamil/Hindi quality.
