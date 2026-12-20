/** Agent audio out. Messages in: {type:"audio",pcm:ArrayBuffer(PCM16 16 kHz)} | "flush" | "pause" | "resume".
 *  Messages out every 100 ms: {type:"pos", playedMs, bufferedMs, paused, playing, drains}. flush is applied before the next 128-sample block. */
import { PLAYBACK_PREBUFFER, PlaybackRing } from "./ring-buffer";

const REPORT_EVERY_S = 0.1;
const LEVEL_EVERY_S = 0.04;       // loudness of what is REALLY going to the speaker, for lip movement

class PlaybackProcessor extends AudioWorkletProcessor {
  private ring = new PlaybackRing(sampleRate, 120, PLAYBACK_PREBUFFER);
  private paused = false;
  private sinceReport = 0;
  private sinceLevel = 0;
  private energy = 0; private frames = 0;

  constructor() {
    super();
    this.port.onmessage = (e: MessageEvent) => {
      const m = e.data;
      if (m.type === "audio") this.ring.writeBytes(m.pcm as ArrayBuffer);
      else if (m.type === "flush") { this.ring.flush(); this.paused = false; this.report(); }
      else if (m.type === "pause") { this.paused = true; this.ring.setPaused(true); }
      else if (m.type === "resume") { this.paused = false; this.ring.setPaused(false); }
    };
  }

  private report(): void {
    this.sinceReport = 0;
    this.port.postMessage({ type: "pos", playedMs: this.ring.playedMs, bufferedMs: this.ring.bufferedMs, paused: this.paused,
      playing: this.ring.playing, drains: this.ring.drains });
  }

  process(_in: Float32Array[][], outputs: Float32Array[][]): boolean {
    const out = outputs[0];
    if (!out?.length) return true;
    this.ring.read(out[0]);
    for (let i = 0; i < out[0].length; i++) this.energy += out[0][i] * out[0][i];
    this.frames += out[0].length;
    for (let c = 1; c < out.length; c++) out[c].set(out[0]);
    this.sinceReport += out[0].length / sampleRate;
    this.sinceLevel += out[0].length / sampleRate;
    if (this.sinceLevel >= LEVEL_EVERY_S) {
      this.port.postMessage({ type: "lvl", level: Math.sqrt(this.energy / Math.max(1, this.frames)) });
      this.sinceLevel = 0; this.energy = 0; this.frames = 0;
    }
    if (this.sinceReport >= REPORT_EVERY_S) this.report();
    return true;
  }
}
registerProcessor("playback", PlaybackProcessor);
