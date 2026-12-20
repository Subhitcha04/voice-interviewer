/** Browser glue: mic -> worklet -> WS, WS -> playback worklet, local barge-in hold, heartbeat, reconnect.
 *  Not unit-tested (needs a real mic/AudioContext): see docs/MANUAL_TESTS.md. Every decision lives in the pure modules. */
import { VadGate } from "../audio/vad";
import { BargeGuard, type BargeAction } from "./barge-guard";
import { backoffMs, closeAction, MAX_ATTEMPTS } from "./backoff";
import type { ServerMsg } from "./reducer";
import { closingAudioDone } from "./completion";
import { admit, SeqBuffer } from "./seq-buffer";

export type Connection = "idle" | "connecting" | "live" | "reconnecting" | "closed" | "failed";
export interface ClientHooks {
  onMessage(m: ServerMsg): void;
  onConnection(c: Connection, info: { attempt?: number; rttMs?: number; reason?: string }): void;
  onLevel(rmsDb: number, speaking: boolean): void;
  /** Debug counters for the dev page: local pauses triggered, and times the playback queue ran dry. */
  onStats?(s: { holds: number; drains: number }): void;
  /** RMS (0..1) of the agent audio actually being played, ~25 times a second. Drives the interviewer's lips. */
  onAgentLevel?(level: number): void;
}
const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** Where a connect gets its single-use ticket. The product page asks the real API (consent already recorded, resume token in a
 *  header); the dev page keeps the S4 /dev/ticket. `fatal` = the server refused for good (finished, withdrawn): do not retry. */
export class TicketRefused extends Error { constructor(message: string, readonly code: string) { super(message); } }
export type TicketProvider = (sessionId: string) => Promise<{ session_id: string; ticket: string }>;
export interface ClientOptions { ticket?: TicketProvider; sessionId?: string; api?: string }

export class VoiceClient {
  private ws: WebSocket | null = null;
  private ctx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private playback: AudioWorkletNode | null = null;
  private sid = "";
  private readonly seq = new SeqBuffer(0);          // single source of truth for resume_after_seq
  private attempt = 0;
  private takenOver = false;
  private stopped = true;
  private audible = false;
  private playedMs = 0;
  private sawPlaying = false;                       // true from the first audible sample until the queue empties / flushes
  private holds = 0;
  private lastStats = "";
  private closing = false;                          // the interview ended: let the queued agent audio finish, take no more mic input
  private timers: ReturnType<typeof setInterval>[] = [];
  private retry: ReturnType<typeof setTimeout> | null = null;
  private readonly vad = new VadGate();
  private readonly guard = new BargeGuard({ resumeAfterMs: 1500 });

  private readonly api: string;
  private readonly getTicket: TicketProvider;

  constructor(private readonly hooks: ClientHooks, opts: ClientOptions = {}) {
    this.api = opts.api ?? API;
    this.sid = opts.sessionId ?? "";
    this.getTicket = opts.ticket ?? (async (sid) => {
      const r = await fetch(`${this.api}/dev/ticket${sid ? `?session_id=${sid}` : ""}`);
      return (await r.json()) as { session_id: string; ticket: string };
    });
  }

  get sessionId(): string { return this.sid; }

  async start(): Promise<void> {
    this.stopped = false;
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
    this.stream = stream;
    if (this.stopped) return this.teardown();                               // stop() ran while the permission prompt was open
    stream.getAudioTracks()[0].onended = () => this.fail("microphone lost");
    this.ctx = new AudioContext({ latencyHint: "interactive" });
    await this.ctx.audioWorklet.addModule("/worklets/capture-worklet.js");
    await this.ctx.audioWorklet.addModule("/worklets/playback-worklet.js");
    if (this.stopped) return this.teardown();
    const cap = new AudioWorkletNode(this.ctx, "capture", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
    const mute = this.ctx.createGain(); mute.gain.value = 0;              // keeps the capture node pulled without echoing the mic
    this.ctx.createMediaStreamSource(this.stream).connect(cap); cap.connect(mute).connect(this.ctx.destination);
    cap.port.onmessage = (e) => this.onFrame(e.data.bytes as ArrayBuffer, e.data.rmsDb as number);
    this.playback = new AudioWorkletNode(this.ctx, "playback", { numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1] });
    this.playback.connect(this.ctx.destination);
    this.playback.port.onmessage = (e) => { if (e.data?.type === "lvl") this.hooks.onAgentLevel?.(e.data.level as number); else this.onPlaybackReport(e.data); };
    await this.ctx.resume();
    if (this.stopped) return this.teardown();
    this.timers.push(setInterval(() => this.run(this.guard.onTick(performance.now())), 50));
    this.timers.push(setInterval(() => this.send({ type: "heartbeat", client_ts: Date.now() / 1000, last_seq: this.seq.last }), 5000));
    await this.connect();
  }

  stop(): void {
    const wasRunning = !this.stopped;
    this.teardown();
    if (wasRunning) this.hooks.onConnection("closed", {});
  }

  /** Releases EVERYTHING (mic, context, timers, socket). Idempotent; every exit path (stop, fail, done) goes through it. */
  private teardown(): void {
    this.stopped = true;
    if (this.retry) clearTimeout(this.retry);
    this.retry = null;
    this.timers.forEach(clearInterval); this.timers = [];
    const ws = this.ws; this.ws = null;
    ws?.close(1000, "client left");
    this.stream?.getTracks().forEach((t) => t.stop()); this.stream = null;
    this.ctx?.close().catch(() => { /* already closed */ }); this.ctx = null; this.playback = null;
  }

  private async connect(): Promise<void> {
    this.hooks.onConnection(this.attempt ? "reconnecting" : "connecting", { attempt: this.attempt });
    try {                                                                    // a fresh ticket for EVERY connect
      const t = await this.getTicket(this.sid);
      if (this.stopped) return;                                              // stop() ran during the fetch: open nothing
      this.sid = t.session_id;
      const ws = new WebSocket(`${this.api.replace(/^http/, "ws")}/ws/sessions/${this.sid}?ticket=${encodeURIComponent(t.ticket)}`);
      ws.binaryType = "arraybuffer";
      this.ws = ws;
      ws.onopen = () => ws.send(JSON.stringify({ type: "hello", resume_after_seq: this.seq.last, sample_rate: 16000 }));
      ws.onmessage = (e) => this.onWsMessage(e.data);
      ws.onclose = (e) => this.onClose(ws, e.code);
    } catch (e) {
      if (e instanceof TicketRefused) this.fail(e.code);                    // finished / withdrawn / bad token: retrying cannot help
      else this.scheduleRetry();
    }
  }

  private onWsMessage(data: string | ArrayBuffer): void {
    if (typeof data !== "string") {                                          // agent TTS
      this.audible = true;
      this.playback?.port.postMessage({ type: "audio", pcm: data }, [data]);
      return;
    }
    const m = JSON.parse(data) as ServerMsg;
    if (m.type === "ready") { this.attempt = 0; this.hooks.onConnection("live", {}); }
    else if (m.type === "playback_flush") { this.run(this.guard.onServerFlush()); this.audible = false; this.sawPlaying = false; }
    else if (m.type === "session_taken_over") this.takenOver = true;
    else if (m.type === "heartbeat_ack") this.hooks.onConnection("live", { rttMs: Math.round(Date.now() - m.client_ts * 1000) });
    else if (m.type === "event" || m.type === "replay") {
      const { accepted, gap } = admit(this.seq, m.type === "event" ? [m.event] : m.events);
      const ok = m.type === "event" ? accepted.length ? m : null : { ...m, events: accepted };
      if (ok) this.hooks.onMessage(ok);
      if (gap) this.reconnectAfterGap();                                     // never skip an event: resume from the last applied seq
      return;
    }
    this.hooks.onMessage(m);
  }

  private reconnectAfterGap(): void {
    const ws = this.ws; this.ws = null;                                      // detach first so its close is not seen as a failure
    ws?.close(1000, "seq gap");
    this.scheduleRetry();
  }

  private onClose(ws: WebSocket, code: number): void {
    if (ws !== this.ws) return;
    this.ws = null;
    const a = closeAction(code, this.takenOver);
    if (this.stopped) return;
    if (a === "done") this.finishAfterAudio(String(code));
    else if (a === "stop") this.fail(`closed ${code}`);
    else this.scheduleRetry();
  }

  /** A normal close = the interview is over. Releasing the AudioContext now would cut off the closing sentence that is
   *  still queued in the playback worklet, so wait for the queue to empty (bounded), then release everything. */
  private finishAfterAudio(reason: string): void {
    this.closing = true;
    const t0 = performance.now();
    const check = () => {
      if (this.stopped) return;                                              // stop() / teardown already ran
      if (closingAudioDone(this.audible, performance.now() - t0)) { this.teardown(); this.hooks.onConnection("closed", { reason }); return; }
      setTimeout(check, 100);
    };
    check();
  }

  private scheduleRetry(): void {
    if (this.stopped) return;
    if (this.attempt >= MAX_ATTEMPTS) return this.fail("could not reconnect");
    this.hooks.onConnection("reconnecting", { attempt: this.attempt + 1 });
    this.retry = setTimeout(() => { this.attempt++; void this.connect(); }, backoffMs(this.attempt));
  }

  private fail(reason: string): void { this.teardown(); this.hooks.onConnection("failed", { reason }); }

  private onFrame(buf: ArrayBuffer, rmsDb: number): void {
    if (this.closing) return;                                                // finishing: no barge-in over the closing line
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(buf);
    this.vad.setAgentSpeaking(this.audible);
    const ev = this.vad.process(rmsDb);
    this.hooks.onLevel(rmsDb, this.vad.active);
    if (ev === "speech_start" || this.vad.active) this.run(this.guard.onLocalSpeech(performance.now(), this.audible));  // still talking after a timed-out hold: hold again
  }

  private onPlaybackReport(m: { playedMs: number; bufferedMs: number; paused: boolean; playing: boolean; drains: number }): void {
    this.playedMs = m.playedMs;
    this.audible = m.bufferedMs > 0;
    if (m.playing && !this.sawPlaying) {            // the first sample the speaker really plays: the caption goes up NOW, with the voice
      this.sawPlaying = true;
      this.hooks.onMessage({ type: "playback_started" });
    } else if (m.bufferedMs <= 0) this.sawPlaying = false;
    const stats = `${this.holds}/${m.drains}`;
    if (stats !== this.lastStats) { this.lastStats = stats; this.hooks.onStats?.({ holds: this.holds, drains: m.drains }); }
    if (this.audible && !m.paused) this.send({ type: "playback_position", played_ms: Math.round(m.playedMs) });
  }

  private run(actions: BargeAction[]): void {
    for (const a of actions) {
      if (a === "pause") { this.holds++; this.playback?.port.postMessage({ type: "pause" }); }
      else if (a === "resume") this.playback?.port.postMessage({ type: "resume" });
      else if (a === "flush") this.playback?.port.postMessage({ type: "flush" });
      else if (a === "send_barge_in") this.send({ type: "barge_in", played_ms: Math.round(this.playedMs) });
    }
  }

  private send(obj: object): void { if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(obj)); }
}
