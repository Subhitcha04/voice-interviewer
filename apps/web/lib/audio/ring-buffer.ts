/** Playback queue at DEVICE rate. Agent audio (PCM16 16 kHz) is resampled on write; the audio thread reads it.
 *  played_ms counts only real audio handed to the speaker (underrun silence and paused time do not count).
 *  flush() is O(1) and total: nothing buffered or half-resampled survives it. */
import { StreamResampler } from "./resampler";

/** Jitter buffer. Gnani streams TTS in bursts, and playing each chunk the instant it arrives turned every gap between
 *  bursts into an audible break (S5 GATE). So playback starts only once `prebufferMs` is queued, or after `maxWaitMs`
 *  so a short utterance is never held back for good, and it re-buffers whenever the queue runs dry. Costs at most
 *  `prebufferMs` of extra first-audio latency. */
export interface JitterOptions { prebufferMs: number; maxWaitMs: number }
export const PLAYBACK_PREBUFFER: JitterOptions = { prebufferMs: 250, maxWaitMs: 400 };

export class PlaybackRing {
  private chunks: Float32Array[] = [];
  private head = 0;                    // read offset into chunks[0]
  private buffered = 0;
  private played = 0;
  private paused = false;
  private rs: StreamResampler;
  private primed: boolean;
  private waited = 0;                  // samples of silence emitted while holding audio back
  overflowed = false;
  /** Times the queue ran dry after playing (the end of every utterance counts too: compare with the utterance count). */
  drains = 0;

  constructor(
    private readonly rate: number,
    private readonly maxSeconds = 120,
    private readonly jitter: JitterOptions = { prebufferMs: 0, maxWaitMs: 0 },
  ) {
    this.rs = new StreamResampler(16000, rate);
    this.primed = jitter.prebufferMs <= 0;
  }

  /** True while real audio is going to the speaker (primed, not paused, something queued). */
  get playing(): boolean { return this.primed && !this.paused && this.buffered > 0; }

  get playedMs(): number { return (this.played / this.rate) * 1000; }
  get bufferedMs(): number { return (this.buffered / this.rate) * 1000; }

  private carry = -1;                  // a stray odd byte from the previous chunk (-1 = none); see writeBytes

  /** Raw network bytes (PCM16 little-endian). A chunk may end mid-sample; `new Int16Array(oddLength)` THROWS, which dropped the
   *  chunk and shifted every later byte by one (static). So an odd trailing byte is held and joined to the next chunk. */
  writeBytes(buf: ArrayBuffer): void {
    let u = new Uint8Array(buf);
    if (this.carry >= 0) { const m = new Uint8Array(u.length + 1); m[0] = this.carry; m.set(u, 1); u = m; this.carry = -1; }
    if (u.length & 1) { this.carry = u[u.length - 1]; u = u.subarray(0, u.length - 1); }
    const n = u.length >> 1;
    if (!n) return;
    const pcm = new Int16Array(n);
    for (let k = 0; k < n; k++) { const v = u[2 * k] | (u[2 * k + 1] << 8); pcm[k] = v & 0x8000 ? v - 0x10000 : v; }
    this.writePcm16(pcm);
  }

  writePcm16(pcm: Int16Array): void {
    const f = new Float32Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) f[i] = pcm[i] / 32768;
    const y = this.rs.push(f);
    const room = Math.max(0, Math.floor(this.maxSeconds * this.rate) - this.buffered);
    if (y.length > room) { this.overflowed = true; if (room === 0) return; this.append(y.subarray(0, room)); return; }
    this.append(y);
  }

  private append(y: Float32Array): void { if (y.length) { this.chunks.push(y); this.buffered += y.length; } }

  setPaused(p: boolean): void { this.paused = p; }

  /** Fill `out`; returns how many samples were real audio. The rest is silence. */
  read(out: Float32Array): number {
    out.fill(0);
    if (this.paused) return 0;
    if (!this.primed) {
      if (this.buffered <= 0) { this.waited = 0; return 0; }
      this.waited += out.length;
      const waitedLongEnough = this.waited >= (this.jitter.maxWaitMs / 1000) * this.rate;
      if (this.bufferedMs >= this.jitter.prebufferMs || waitedLongEnough) this.primed = true;
      else return 0;
    }
    let n = 0;
    while (n < out.length && this.chunks.length) {
      const c = this.chunks[0];
      const take = Math.min(out.length - n, c.length - this.head);
      out.set(c.subarray(this.head, this.head + take), n);
      n += take; this.head += take;
      if (this.head >= c.length) { this.chunks.shift(); this.head = 0; }
    }
    this.buffered -= n; this.played += n;
    if (n > 0 && this.buffered <= 0) {                    // ran dry: count it and (if configured) buffer again before resuming
      this.drains++;
      if (this.jitter.prebufferMs > 0) { this.primed = false; this.waited = 0; }
    }
    return n;
  }

  /** Drop all buffered audio now. Returns the milliseconds dropped. */
  flush(): number {
    const dropped = this.bufferedMs;
    this.chunks = []; this.head = 0; this.buffered = 0; this.played = 0;
    this.primed = this.jitter.prebufferMs <= 0; this.waited = 0;
    this.rs.reset(); this.carry = -1;
    this.paused = false;              // a flush ends any local hold: the NEXT utterance must be audible
    this.overflowed = false;
    return dropped;
  }
}
