import { describe, expect, it } from "vitest";
import { NaturalMotion, type FaceMode } from "../lib/motion/natural-motion";

function rng(seed: number) { let s = seed >>> 0; return () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 2 ** 32; }; }
interface Seg { until: number; mode: FaceMode; speaking?: boolean; level?: number }
function run(seed: number, segs: Seg[], step = 16) {
  const m = new NaturalMotion(rng(seed)); const poses: { t: number; p: ReturnType<NaturalMotion["update"]> }[] = [];
  let i = 0;
  for (let t = 0; t <= segs[segs.length - 1].until; t += step) {
    while (t > segs[i].until) i++;
    const s = segs[i];
    poses.push({ t, p: m.update(t, { mode: s.mode, candidateSpeaking: !!s.speaking, agentLevel: s.level ?? 0 }) });
  }
  return { m, poses };
}
// a candidate answering for 2 minutes: speech bursts of 2.5-7 s separated by 0.6-2 s pauses (irregular, like a person)
const answer = (): Seg[] => {
  const r = rng(100); const out: Seg[] = []; let t = 0;
  while (t < 120000) { t += 2500 + r() * 4500; out.push({ until: t, mode: "listening", speaking: true }); t += 600 + r() * 1400; out.push({ until: t, mode: "listening", speaking: false }); }
  return out;
};

describe("NaturalMotion", () => {
  it("never nods when the candidate is not speaking", () => {
    const { m } = run(1, [{ until: 120000, mode: "waiting" }]);
    expect(m.nods.length).toBe(0);
  });
  it("nods occasionally while the candidate answers, not on every pause", () => {
    const { m } = run(2, answer());
    expect(m.nods.length).toBeGreaterThanOrEqual(5);          // 2 minutes of talking
    expect(m.nods.length).toBeLessThanOrEqual(16);            // and far fewer than the ~25 pauses
  });
  it("keeps 5 s or more between nods and does not nod at a fixed interval", () => {
    const { m } = run(3, answer());
    const gaps = m.nods.slice(1).map((t, i) => t - m.nods[i]);
    expect(Math.min(...gaps)).toBeGreaterThanOrEqual(5000);
    expect(new Set(gaps.map((g) => Math.round(g / 500))).size).toBeGreaterThan(2);
  });
  it("blinks at irregular 2.2-6.5 s intervals", () => {
    const { m } = run(4, [{ until: 60000, mode: "waiting" }]);
    const gaps = m.blinks.slice(1).map((t, i) => t - m.blinks[i]);
    expect(gaps.length).toBeGreaterThan(8);
    for (const g of gaps) { expect(g).toBeGreaterThan(2000); expect(g).toBeLessThan(7000); }
    expect(new Set(gaps.map((g) => Math.round(g / 300))).size).toBeGreaterThan(3);
  });
  it("moves the lips only while speaking, following the audio level", () => {
    const { poses } = run(5, [{ until: 3000, mode: "speaking", level: 0.2 }, { until: 6000, mode: "listening", speaking: true, level: 0.9 }]);
    const during = poses.filter((x) => x.t > 1000 && x.t <= 3000).map((x) => x.p.mouth);
    const whileCandidate = poses.filter((x) => x.t > 4000).map((x) => x.p.mouth);
    expect(Math.max(...during)).toBeGreaterThan(0.4);
    expect(Math.max(...whileCandidate)).toBe(0);              // even though agentLevel was still high: no lip movement
  });
  it("closes the mouth when speech ends and keeps it shut when level is zero", () => {
    const { poses } = run(6, [{ until: 2000, mode: "speaking", level: 0.5 }, { until: 3000, mode: "waiting" }]);
    expect(poses[poses.length - 1].p.mouth).toBe(0);
    const { poses: q } = run(6, [{ until: 2000, mode: "speaking", level: 0 }]);
    expect(Math.max(...q.map((x) => x.p.mouth))).toBeLessThan(0.01);
  });
  it("thinking tilts the head and glances up; paused and error stay nearly still", () => {
    const think = run(7, [{ until: 4000, mode: "thinking" }]).poses.pop()!.p;
    expect(think.hr).toBeGreaterThan(0.8); expect(think.gy).toBeLessThan(-1);
    const still = run(7, [{ until: 8000, mode: "error" }]).poses;
    expect(Math.max(...still.map((x) => Math.abs(x.p.hx)))).toBeLessThan(1.5);
  });
  it("is deterministic for a given random source", () => {
    expect(run(9, answer()).m.nods).toEqual(run(9, answer()).m.nods);
  });
});
