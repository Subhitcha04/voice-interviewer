import { describe, expect, it } from "vitest";
import { BargeGuard } from "../lib/realtime/barge-guard";

describe("BargeGuard (local pause, server decides)", () => {
  it("pauses and reports barge_in as soon as the user starts talking over audible agent audio", () => {
    const g = new BargeGuard({ resumeAfterMs: 1500 });
    expect(g.onLocalSpeech(0, true)).toEqual(["pause", "send_barge_in"]);
  });

  it("does nothing when the agent is not audible (that is just the candidate answering)", () => {
    expect(new BargeGuard().onLocalSpeech(0, false)).toEqual([]);
  });

  it("reports barge_in once per hold, not on every VAD blip", () => {
    const g = new BargeGuard();
    g.onLocalSpeech(0, true);
    expect(g.onLocalSpeech(200, true)).toEqual([]);
  });

  it("discards the held audio when the server confirms with playback_flush", () => {
    const g = new BargeGuard({ resumeAfterMs: 1500 });
    g.onLocalSpeech(0, true);
    expect(g.onServerFlush()).toEqual(["flush"]);
    expect(g.onTick(5000)).toEqual([]);                          // no late resume after a flush
  });

  it("resumes if the server never confirms (false trigger: echo, cough, backchannel)", () => {
    const g = new BargeGuard({ resumeAfterMs: 1500 });
    g.onLocalSpeech(1000, true);
    expect(g.onTick(2400)).toEqual([]);
    expect(g.onTick(2500)).toEqual(["resume"]);
    expect(g.onTick(9000)).toEqual([]);                          // only once
  });

  it("can pause again after resuming", () => {
    const g = new BargeGuard({ resumeAfterMs: 1500 });
    g.onLocalSpeech(0, true);
    g.onTick(1500);
    expect(g.onLocalSpeech(2000, true)).toEqual(["pause", "send_barge_in"]);
  });

  it("a server flush with no local trigger still flushes (server-side barge from STT)", () => {
    expect(new BargeGuard().onServerFlush()).toEqual(["flush"]);
  });
});

describe("BargeGuard while the candidate keeps talking (S5 GATE: the agent stuttered during a real interruption)", () => {
  it("never resumes while local speech is still going on, however long the server takes to confirm", () => {
    const g = new BargeGuard({ resumeAfterMs: 1500 });
    g.onLocalSpeech(0, true);
    for (let t = 32; t <= 6000; t += 32) {
      expect(g.onLocalSpeech(t, true)).toEqual([]);              // VAD still active: refresh, do not re-send barge_in
      expect(g.onTick(t)).toEqual([]);                           // so the agent is NOT resumed over the candidate
    }
  });

  it("resumes only after the candidate has been quiet for resumeAfterMs (a cough, not a barge-in)", () => {
    const g = new BargeGuard({ resumeAfterMs: 1500 });
    g.onLocalSpeech(0, true);
    g.onLocalSpeech(300, true);                                  // the cough lasted 300 ms
    expect(g.onTick(1799)).toEqual([]);
    expect(g.onTick(1800)).toEqual(["resume"]);
  });

  it("a server flush during continuous speech still discards the audio", () => {
    const g = new BargeGuard({ resumeAfterMs: 1500 });
    g.onLocalSpeech(0, true);
    g.onLocalSpeech(2000, true);
    expect(g.onServerFlush()).toEqual(["flush"]);
    expect(g.onTick(9000)).toEqual([]);
  });
});
