import { describe, expect, it } from "vitest";
import { StreamResampler } from "../lib/audio/resampler";
import { chunks, concat, sine, toneMag } from "./signals";

function run(inRate: number, outRate: number, x: Float32Array, block = 128): Float32Array {
  const r = new StreamResampler(inRate, outRate);
  return concat(chunks(x, block).map((c) => r.push(c)));
}

describe("StreamResampler", () => {
  it.each([[48000, 16000], [44100, 16000], [16000, 48000], [16000, 44100], [16000, 16000]])(
    "%i -> %i keeps a 1 kHz tone at its amplitude and length ratio", (a, b) => {
      const y = run(a, b, sine(1000, a, 1.0));
      expect(Math.abs(y.length - b)).toBeLessThan(64);                 // ~1 s of output, minus filter latency
      const mid = Math.floor(y.length / 4);
      expect(toneMag(y, 1000, b, mid, mid * 3)).toBeGreaterThan(0.47); // amp 0.5, < 6% error
      expect(toneMag(y, 1000, b, mid, mid * 3)).toBeLessThan(0.53);
    });

  it("removes content above the new Nyquist instead of aliasing it", () => {
    // 10 kHz at 48 kHz is above 8 kHz Nyquist of 16 kHz: linear/no-filter resampling would fold it to 6 kHz.
    const y = run(48000, 16000, sine(10000, 48000, 1.0));
    const mid = Math.floor(y.length / 4);
    expect(toneMag(y, 6000, 16000, mid, mid * 3)).toBeLessThan(0.02);
  });

  it("is independent of how the input is chunked", () => {
    const x = sine(440, 48000, 0.5);
    const a = run(48000, 16000, x, 128), b = run(48000, 16000, x, 977);
    expect(a.length).toBe(b.length);
    for (let i = 0; i < a.length; i++) expect(a[i]).toBeCloseTo(b[i], 5);
  });

  it("emits nothing but loses nothing on empty input", () => {
    const r = new StreamResampler(48000, 16000);
    expect(r.push(new Float32Array(0)).length).toBe(0);
  });
});
