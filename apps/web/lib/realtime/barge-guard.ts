/** Local barge-in is a HOLD, not a decision. Server STT decides (docs/PROTOCOL.md): the client pauses at once so the
 *  user is not talked over, tells the server, and only DISCARDS the audio when the server sends playback_flush.
 *  If no flush comes (echo, cough, backchannel the server ignores) playback resumes once the candidate has been quiet
 *  for `resumeAfterMs`. It is measured from the LAST local speech, not the first: Gnani only confirms after the
 *  candidate stops talking (+600 ms), so resuming 1.5 s after onset made the agent talk over a real interruption and
 *  stutter (pause, resume, pause) -- found in the S5 GATE. */
export type BargeAction = "pause" | "send_barge_in" | "flush" | "resume";

export class BargeGuard {
  private lastSpeechAt: number | null = null;   // non-null = holding
  private readonly resumeAfterMs: number;

  constructor(opts: { resumeAfterMs?: number } = {}) { this.resumeAfterMs = opts.resumeAfterMs ?? 1500; }

  onLocalSpeech(nowMs: number, agentAudible: boolean): BargeAction[] {
    if (this.lastSpeechAt !== null) { this.lastSpeechAt = nowMs; return []; }   // still talking: extend the hold
    if (!agentAudible) return [];
    this.lastSpeechAt = nowMs;
    return ["pause", "send_barge_in"];
  }

  onServerFlush(): BargeAction[] { this.lastSpeechAt = null; return ["flush"]; }

  onTick(nowMs: number): BargeAction[] {
    if (this.lastSpeechAt === null || nowMs - this.lastSpeechAt < this.resumeAfterMs) return [];
    this.lastSpeechAt = null;
    return ["resume"];
  }
}
