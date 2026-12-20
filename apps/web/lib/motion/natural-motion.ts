/** The interviewer's non-verbal behaviour, as a pure function of time and conversation state (no DOM, no React: unit-tested).
 *
 *  Rules (from the product brief):
 *   - lips move ONLY while the agent's audio is really playing, and follow its loudness; never while the candidate talks
 *   - nodding is occasional and cue-driven: after a short pause that follows a burst of candidate speech, or during a very long
 *     unbroken answer. Gaps between nods are random (5-11 s), a nod is sometimes a double nod, and many cues get no nod at all,
 *     so it never becomes a fixed-frequency loop
 *   - blinks come at random 2.2-6.5 s intervals, sometimes doubled
 *   - head drift is slow and small; "thinking" tilts the head and glances up; paused/error are still and neutral
 *  Output is a Pose; the caller writes it to CSS variables. */
export type FaceMode = "speaking" | "listening" | "thinking" | "waiting" | "paused" | "error";
export interface MotionInput { mode: FaceMode; candidateSpeaking: boolean; agentLevel: number }
export interface Pose {
  hx: number; hy: number;        // head offset, px at the 352-unit face size
  hr: number;                    // head roll, degrees
  blink: number;                 // 0 open .. 1 closed
  mouth: number;                 // 0 closed .. 1 wide open
  smile: number;                 // 0 neutral .. 1 warm
  brow: number;                  // 0 rest .. 1 raised
  gx: number; gy: number;        // gaze offset, px
}
export const REST: Pose = { hx: 0, hy: 0, hr: 0, blink: 0, mouth: 0, smile: 0.25, brow: 0, gx: 0, gy: 0 };

const lerp = (a: number, b: number, k: number) => a + (b - a) * k;
const ease = (rate: number, dtMs: number) => 1 - Math.exp(-rate * dtMs / 1000);   // frame-rate independent smoothing factor

export class NaturalMotion {
  private last = -1;
  private nextBlinkAt: number;
  private blinkAt = -1e9; private doubleBlink = false;
  private nodAt = -1e9; private nodAmp = 0; private nodDouble = false; private pendingNodAt = -1;
  private lastNodAt = -1e9; private minGapMs = 0;
  private speechStart = -1; private lastSpeaking = false; private longSpeechNodDone = false;
  private mouth = 0; private smile = REST.smile; private brow = 0; private tilt = 0; private gx = 0; private gy = 0;
  private readonly ph: number[];
  readonly nods: number[] = [];                  // timestamps of nods that started (for tests / diagnostics)
  readonly blinks: number[] = [];

  constructor(private readonly rng: () => number = Math.random) {
    this.ph = [0, 1, 2, 3, 4].map(() => rng() * Math.PI * 2);
    this.nextBlinkAt = 1200 + rng() * 2500;
    this.minGapMs = this.gap();
  }

  private gap(): number { return 5000 + this.rng() * 6000; }

  update(nowMs: number, inp: MotionInput): Pose {
    const dt = this.last < 0 ? 16 : Math.min(100, nowMs - this.last);
    this.last = nowMs;
    const { mode } = inp;
    const attentive = mode === "listening" || mode === "waiting" || mode === "thinking";

    // ---- cues for a nod --------------------------------------------------------------
    if (mode === "listening" && inp.candidateSpeaking) {
      if (!this.lastSpeaking) { this.speechStart = nowMs; this.longSpeechNodDone = false; }
      if (!this.longSpeechNodDone && nowMs - this.speechStart > 9000 && nowMs - this.lastNodAt > this.minGapMs) {
        this.scheduleNod(nowMs); this.longSpeechNodDone = true;            // a very long unbroken answer: one acknowledging nod
      }
    } else if (this.lastSpeaking && this.speechStart >= 0) {              // a pause just began
      const burst = nowMs - this.speechStart;
      if (burst >= 2200 && nowMs - this.lastNodAt > this.minGapMs && this.rng() < 0.7) this.scheduleNod(nowMs);
      this.speechStart = -1;
    }
    this.lastSpeaking = mode === "listening" && inp.candidateSpeaking;
    if (this.pendingNodAt >= 0 && nowMs >= this.pendingNodAt && attentive) {
      this.pendingNodAt = -1; this.nodAt = nowMs; this.lastNodAt = nowMs; this.nods.push(nowMs);
      this.nodAmp = 3 + this.rng() * 3.5; this.nodDouble = this.rng() < 0.25; this.minGapMs = this.gap();
      this.smile = Math.min(1, this.smile + 0.45);                         // a slight encouraging smile with the nod
    } else if (this.pendingNodAt >= 0 && !attentive) this.pendingNodAt = -1;

    // ---- blink ---------------------------------------------------------------------------
    if (nowMs >= this.nextBlinkAt) {
      this.blinkAt = nowMs; this.blinks.push(nowMs); this.doubleBlink = this.rng() < 0.12;
      this.nextBlinkAt = nowMs + 2200 + this.rng() * 4300;
    }
    const blink = this.blinkEnv(nowMs - this.blinkAt);

    // ---- targets per mode ---------------------------------------------------------------
    const calm = mode === "paused" || mode === "error" ? 0.35 : 1;
    const t = nowMs;
    const dx = calm * (1.3 * Math.sin(t / 2300 + this.ph[0]) + 0.6 * Math.sin(t / 970 + this.ph[1]));
    const dy = calm * (0.9 * Math.sin(t / 2700 + this.ph[2]) + 0.4 * Math.sin(t / 1100 + this.ph[3]));
    const roll = calm * 0.55 * Math.sin(t / 3300 + this.ph[4]);
    const k = ease(5, dt);
    this.tilt = lerp(this.tilt, mode === "thinking" ? 1.6 : 0, ease(2.2, dt));
    this.gx = lerp(this.gx, mode === "thinking" ? -2.2 : 0, ease(3, dt));
    this.gy = lerp(this.gy, mode === "thinking" ? -1.8 : 0, ease(3, dt));
    const smileTarget = mode === "listening" || mode === "waiting" ? 0.3 : mode === "speaking" ? 0.35 : 0.2;
    this.smile = lerp(this.smile, smileTarget, ease(0.9, dt));
    this.brow = lerp(this.brow, mode === "thinking" ? 0.55 : mode === "listening" && inp.candidateSpeaking ? 0.2 : 0, ease(2.5, dt));

    // ---- mouth: driven by the real playback loudness, and only while the agent is speaking ------
    const want = mode === "speaking" ? Math.min(1, Math.max(0, inp.agentLevel) * 3.4) : 0;
    this.mouth = lerp(this.mouth, want, want > this.mouth ? ease(30, dt) : ease(14, dt));   // fast attack, slightly slower release
    if (mode !== "speaking" && this.mouth < 0.02) this.mouth = 0;

    // ---- nod envelope: a dip and return (optionally twice) ---------------------------------
    let nodY = 0;
    const nt = nowMs - this.nodAt;
    if (nt >= 0 && nt < 1300) {
      const dip = (u: number) => (u > 0 && u < 1 ? Math.sin(Math.PI * u) : 0);
      nodY = this.nodAmp * (dip(nt / 650) + (this.nodDouble ? 0.7 * dip((nt - 520) / 650) : 0));
    }
    return {
      hx: dx, hy: dy + nodY, hr: roll + this.tilt + nodY * 0.22, blink, mouth: this.mouth,
      smile: this.smile, brow: this.brow, gx: this.gx + 0 * k, gy: this.gy,
    };
  }

  private scheduleNod(nowMs: number): void { this.pendingNodAt = nowMs + 180 + this.rng() * 280; }   // people react a beat after the cue

  private blinkEnv(ms: number): number {
    const one = (u: number) => (u < 0 || u > 150 ? 0 : u < 55 ? u / 55 : 1 - (u - 55) / 95);
    return Math.max(one(ms), this.doubleBlink ? one(ms - 230) : 0);
  }
}
