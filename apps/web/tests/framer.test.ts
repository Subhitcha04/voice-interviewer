import { describe, expect, it } from "vitest";
import { FRAME_BYTES, Framer, floatToInt16 } from "../lib/audio/framer";
import { chunks, sine } from "./signals";

describe("floatToInt16", () => {
  it("saturates instead of wrapping", () => {
    const o = floatToInt16(new Float32Array([2, -2, 1, -1, 0, 0.5]));
    expect(Array.from(o)).toEqual([32767, -32768, 32767, -32768, 0, 16384]);
  });
  it("maps NaN to silence", () => expect(floatToInt16(new Float32Array([NaN]))[0]).toBe(0));
});

describe("Framer", () => {
  it("only ever emits exactly 1024-byte frames, whatever the chunking", () => {
    for (const size of [1, 7, 128, 511, 512, 513, 4000]) {
      const f = new Framer();
      const out: Uint8Array[] = [];
      for (const c of chunks(sine(300, 16000, 1.0), size)) out.push(...f.push(c).map((x) => x.bytes));
      expect(out.length).toBe(Math.floor(16000 / 512));
      for (const b of out) expect(b.byteLength).toBe(FRAME_BYTES);
    }
  });

  it("loses and duplicates no samples across chunk boundaries", () => {
    const x = sine(300, 16000, 0.5);
    const f = new Framer();
    const frames = chunks(x, 333).flatMap((c) => f.push(c).map((fr) => fr.bytes));
    const got = new Int16Array(frames.length * 512);
    frames.forEach((b, i) => got.set(new Int16Array(b.buffer, b.byteOffset, 512), i * 512));
    const want = floatToInt16(x);
    for (let i = 0; i < got.length; i++) expect(got[i]).toBe(want[i]);
  });

  it("reports an rms in dBFS for each frame", () => {
    const f = new Framer();
    const [fr] = f.push(sine(300, 16000, 0.032, 0.5));
    expect(fr.rmsDb).toBeGreaterThan(-10.5);                    // 0.5 amp sine = -9 dBFS
    expect(fr.rmsDb).toBeLessThan(-8);
    expect(new Framer().push(new Float32Array(512))[0].rmsDb).toBe(-120);
  });

  it("is little-endian PCM16", () => {
    const [fr] = new Framer().push(new Float32Array(512).fill(0.5));
    expect(fr.bytes[0]).toBe(0x00);
    expect(fr.bytes[1]).toBe(0x40);                             // 16384 = 0x4000
  });
});
