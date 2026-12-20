import { describe, expect, it } from "vitest";
import { VadGate } from "../lib/audio/vad";

const FLOOR = -60, SPEECH = -25;   // dBFS per 32 ms frame
function feed(v: VadGate, levels: number[]): (string | null)[] { return levels.map((l) => v.process(l)); }
const rep = (x: number, n: number) => Array<number>(n).fill(x);
const calibrated = () => { const v = new VadGate(); feed(v, rep(FLOOR, 20)); return v; };

describe("VadGate", () => {
  it("fires speech_start within two 32 ms frames of onset (about 100 ms with capture latency)", () => {
    const v = calibrated();
    const ev = feed(v, [...rep(SPEECH, 6)]);
    expect(ev.indexOf("speech_start")).toBe(1);        // 2nd loud frame = 64 ms after onset
    expect(ev.filter((e) => e === "speech_start").length).toBe(1);
  });

  it("ignores a single loud frame (a click)", () => {
    const v = calibrated();
    expect(feed(v, [SPEECH, ...rep(FLOOR, 10), SPEECH, ...rep(FLOOR, 10)])).not.toContain("speech_start");
  });

  it("does not trigger on steady room noise, even a loud one present from the start", () => {
    const v = new VadGate();
    expect(feed(v, rep(-42, 300))).not.toContain("speech_start");
  });

  it("does not trigger on a small rise in the noise (below the on margin)", () => {
    const v = calibrated();
    expect(feed(v, rep(FLOOR + 8, 100))).not.toContain("speech_start");
  });

  it("has hysteresis: a level between the on and off thresholds never starts speech, but does not end it", () => {
    const between = FLOOR + 9;                          // above off margin (6), below on margin (12)
    const v = calibrated();
    expect(feed(v, rep(between, 50))).not.toContain("speech_start");
    const v2 = calibrated();
    feed(v2, rep(SPEECH, 4));
    expect(feed(v2, rep(between, 100))).not.toContain("speech_end");
  });

  it("rides out a short dip inside speech and ends exactly once after the hangover", () => {
    const v = calibrated();
    const ev = feed(v, [...rep(SPEECH, 10), ...rep(FLOOR, 8), ...rep(SPEECH, 10), ...rep(FLOOR, 40)]);
    expect(ev.filter((e) => e === "speech_start").length).toBe(1);
    expect(ev.filter((e) => e === "speech_end").length).toBe(1);
    expect(ev.lastIndexOf("speech_end")).toBeGreaterThan(28);
  });

  it("does not learn speech as noise: the floor stays put during a long utterance", () => {
    const v = calibrated();
    feed(v, rep(SPEECH, 200));
    expect(v.noiseFloorDb).toBeLessThan(-55);
    expect(feed(v, rep(FLOOR, 30))).toContain("speech_end");
  });

  it("needs a higher level while the agent is speaking (echo margin)", () => {
    const echo = FLOOR + 14;                            // fires normally, not with the extra margin
    const quiet = calibrated();
    expect(feed(quiet, rep(echo, 6))).toContain("speech_start");
    const talking = calibrated();
    talking.setAgentSpeaking(true);
    expect(feed(talking, rep(echo, 50))).not.toContain("speech_start");
    expect(feed(talking, rep(SPEECH, 10))).toContain("speech_start");   // sustained (8 frames = 256 ms) while the agent is audible
  });
});

describe("VadGate while the agent is audible (S5 GATE: the pause was too twitchy)", () => {
  const loud = -15;                                               // well above floor + margin + agentExtra
  const agentCalibrated = () => { const v = calibrated(); v.setAgentSpeaking(true); return v; };

  it("needs sustained sound (about 256 ms) before it calls it speech, so a cough or click does not pause the agent", () => {
    const v = agentCalibrated();
    expect(feed(v, rep(loud, 7))).not.toContain("speech_start");  // 224 ms
    const v2 = agentCalibrated();
    const ev = feed(v2, rep(loud, 10));
    expect(ev.indexOf("speech_start")).toBe(7);                   // 8th loud frame = 256 ms
  });

  it("an interrupted run of loud frames starts the count again", () => {
    const v = agentCalibrated();
    expect(feed(v, [...rep(loud, 6), FLOOR, ...rep(loud, 6)])).not.toContain("speech_start");
  });

  it("still starts in 2 frames when the agent is silent (the candidate answering)", () => {
    const v = calibrated();
    expect(feed(v, rep(SPEECH, 4)).indexOf("speech_start")).toBe(1);
  });
});
