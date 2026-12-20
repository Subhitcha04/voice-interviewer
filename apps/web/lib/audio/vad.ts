/** Energy VAD gate with hysteresis, for the client-side barge-in trigger. Fed one RMS (dBFS) per 32 ms frame.
 *  Thresholds are constants, NOT tuned on a human voice yet (docs/MANUAL_TESTS.md): tune at the S4 gate. */
export type VadEvent = "speech_start" | "speech_end" | null;

export interface VadOptions {
  onMarginDb: number;        // over the noise floor to start
  offMarginDb: number;       // over the noise floor to stay active (< onMargin: hysteresis)
  agentExtraDb: number;      // extra to start while the agent is audible (echo residue)
  absMinDb: number;          // never start below this level
  onsetFrames: number;       // consecutive loud frames to start (2 = 64 ms)
  agentOnsetFrames: number;  // ... while the agent is audible (8 = 256 ms): a cough or click must not pause it
  hangoverFrames: number;    // consecutive quiet frames to end (12 = 384 ms)
  calibrateFrames: number;   // first frames just learn the floor
}
export const DEFAULT_VAD: VadOptions = {
  onMarginDb: 12, offMarginDb: 6, agentExtraDb: 8, absMinDb: -50, onsetFrames: 2, agentOnsetFrames: 8, hangoverFrames: 12, calibrateFrames: 10,
};

export class VadGate {
  noiseFloorDb = -60;
  active = false;
  private loud = 0;
  private quiet = 0;
  private seen = 0;
  private agentSpeaking = false;
  private readonly o: VadOptions;

  constructor(opts: Partial<VadOptions> = {}) { this.o = { ...DEFAULT_VAD, ...opts }; }

  setAgentSpeaking(v: boolean): void { this.agentSpeaking = v; }

  process(levelDb: number): VadEvent {
    this.seen++;
    if (this.seen <= this.o.calibrateFrames) {                       // learn the floor, never fire
      this.noiseFloorDb = this.seen === 1 ? levelDb : this.noiseFloorDb + (levelDb - this.noiseFloorDb) / this.seen;
      return null;
    }
    const onAt = Math.max(this.o.absMinDb, this.noiseFloorDb + this.o.onMarginDb + (this.agentSpeaking ? this.o.agentExtraDb : 0));
    const offAt = this.noiseFloorDb + this.o.offMarginDb;
    if (!this.active) {
      if (levelDb < onAt) {                                          // only non-speech frames move the floor
        this.noiseFloorDb += (levelDb - this.noiseFloorDb) * (levelDb < this.noiseFloorDb ? 0.3 : 0.02);
        this.loud = 0;
        return null;
      }
      if (++this.loud >= (this.agentSpeaking ? this.o.agentOnsetFrames : this.o.onsetFrames)) { this.active = true; this.quiet = 0; return "speech_start"; }
      return null;
    }
    if (levelDb >= offAt) { this.quiet = 0; return null; }
    if (++this.quiet >= this.o.hangoverFrames) { this.active = false; this.loud = 0; return "speech_end"; }
    return null;
  }
}
