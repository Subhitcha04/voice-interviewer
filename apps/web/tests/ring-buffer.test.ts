import { describe, expect, it } from "vitest";
import { PlaybackRing } from "../lib/audio/ring-buffer";

const pcm = (n: number, v = 8000) => new Int16Array(n).fill(v);   // n samples at 16 kHz
const read = (r: PlaybackRing, n: number) => { const o = new Float32Array(n); const real = r.read(o); return { o, real }; };

describe("PlaybackRing", () => {
  it("reports played_ms from the samples actually handed to the speaker", () => {
    const r = new PlaybackRing(48000);
    r.writePcm16(pcm(16000));                                   // 1 s
    expect(r.bufferedMs).toBeGreaterThan(990);
    read(r, 24000);                                             // 0.5 s at device rate
    expect(Math.abs(r.playedMs - 500)).toBeLessThanOrEqual(2);
    expect(Math.abs(r.bufferedMs - 500)).toBeLessThanOrEqual(3);
  });

  it("plays silence on underrun and does not count it as played", () => {
    const r = new PlaybackRing(16000);
    r.writePcm16(pcm(1600));                                    // 100 ms
    const { o, real } = read(r, 3200);
    expect(real).toBe(1600);
    expect(o[1599]).not.toBe(0);
    expect(o[1600]).toBe(0);
    expect(r.playedMs).toBe(100);
  });

  it("flush drops everything buffered at once and zeroes the cursor", () => {
    const r = new PlaybackRing(48000);
    r.writePcm16(pcm(32000));
    read(r, 4800);
    const dropped = r.flush();
    expect(dropped).toBeGreaterThan(1800);
    expect(r.bufferedMs).toBe(0);
    expect(r.playedMs).toBe(0);
    const { o, real } = read(r, 480);
    expect(real).toBe(0);
    expect(Math.max(...o)).toBe(0);
  });

  it("after a flush only the new utterance is heard (no stale resampler tail)", () => {
    const r = new PlaybackRing(48000);
    r.writePcm16(pcm(5000, 20000));
    r.flush();
    r.writePcm16(pcm(1600, -8000));
    const { o, real } = read(r, 4800);
    expect(real).toBeGreaterThan(4700);
    expect(Math.max(...o)).toBeLessThan(0.05);                       // the old +0.6 tail must not leak into the new utterance
    for (let i = 600; i < 4000; i++) expect(o[i]).toBeLessThan(0);   // steady negative, nothing positive left over
  });

  it("pause keeps the audio but plays silence and freezes the cursor; resume continues", () => {
    const r = new PlaybackRing(16000);
    r.writePcm16(pcm(3200));
    read(r, 800);
    r.setPaused(true);
    const { o, real } = read(r, 800);
    expect(real).toBe(0);
    expect(Math.max(...o)).toBe(0);
    expect(r.playedMs).toBe(50);
    expect(r.bufferedMs).toBe(150);
    r.setPaused(false);
    expect(read(r, 800).real).toBe(800);
    expect(r.playedMs).toBe(100);
  });

  it("flush while paused drops the held audio", () => {
    const r = new PlaybackRing(16000);
    r.writePcm16(pcm(3200));
    r.setPaused(true);
    r.flush();
    r.setPaused(false);
    expect(read(r, 100).real).toBe(0);
  });

  it("is bounded: an absurdly long stream drops the newest audio and says so", () => {
    const r = new PlaybackRing(16000, 1);                       // 1 s cap
    r.writePcm16(pcm(16000));
    r.writePcm16(pcm(16000));
    expect(r.bufferedMs).toBeLessThanOrEqual(1001);
    expect(r.overflowed).toBe(true);
  });
});

describe("PlaybackRing pause + flush (review finding)", () => {
  it("is audible again after a flush that ended a local hold", () => {
    const r = new PlaybackRing(16000);
    r.writePcm16(pcm(3200));
    r.setPaused(true);
    r.flush();                                   // server confirmed the barge-in
    r.writePcm16(pcm(1600));                     // next utterance
    expect(read(r, 1600).real).toBe(1600);
  });
});

import { PLAYBACK_PREBUFFER } from "../lib/audio/ring-buffer";

describe("PlaybackRing jitter buffer (S5 GATE: the voice broke because audio played the instant a chunk arrived)", () => {
  const jitter = () => new PlaybackRing(16000, 120, PLAYBACK_PREBUFFER);

  it("production config buffers 250 ms before the first sample is played", () => {
    expect(PLAYBACK_PREBUFFER.prebufferMs).toBe(250);
    const r = jitter();
    r.writePcm16(pcm(1600));                                     // 100 ms: not enough yet
    const a = read(r, 800);
    expect(a.real).toBe(0);
    expect(r.playing).toBe(false);
    expect(r.playedMs).toBe(0);
    r.writePcm16(pcm(2400));                                     // now 250 ms buffered
    expect(read(r, 800).real).toBe(800);
    expect(r.playing).toBe(true);
  });

  it("a short utterance still plays: after the max wait it starts with whatever it has", () => {
    const r = jitter();
    r.writePcm16(pcm(1600));                                     // 100 ms, and nothing else ever comes
    let waited = 0, real = 0, total = 0;
    while (total < 1600 && waited < 16000) {
      const x = read(r, 128).real;
      if (x === 0 && total === 0) waited += 128;
      real += x; total += x;
    }
    expect(real).toBe(1600);                                     // all of it was played
    expect(waited).toBeGreaterThanOrEqual(6000);                 // ~400 ms of waiting, not instant
    expect(waited).toBeLessThanOrEqual(6600);
  });

  it("when the buffer runs dry it re-buffers instead of stuttering on single chunks, and counts the drain", () => {
    const r = jitter();
    r.writePcm16(pcm(4800));                                     // 300 ms
    read(r, 4800);                                               // play it all -> dry
    expect(r.drains).toBe(1);
    expect(r.playing).toBe(false);
    r.writePcm16(pcm(1600));                                     // one late small chunk
    expect(read(r, 800).real).toBe(0);                           // held back, no click of a tiny fragment
    r.writePcm16(pcm(3200));                                     // enough now
    expect(read(r, 800).real).toBe(800);
  });

  it("silence between utterances is not counted as a drain", () => {
    const r = jitter();
    for (let i = 0; i < 100; i++) read(r, 128);
    expect(r.drains).toBe(0);
  });

  it("flush clears priming: the next utterance buffers again", () => {
    const r = jitter();
    r.writePcm16(pcm(4800));
    read(r, 800);
    r.flush();
    r.writePcm16(pcm(1600));
    expect(read(r, 800).real).toBe(0);
  });

  it("pausing does not lose priming (a held-then-resumed utterance continues at once)", () => {
    const r = jitter();
    r.writePcm16(pcm(4800));
    read(r, 800);
    r.setPaused(true);
    read(r, 800);
    r.setPaused(false);
    expect(read(r, 800).real).toBe(800);
  });
});

describe("PlaybackRing.writeBytes (odd-sized network chunks)", () => {
  it("joins a chunk split mid-sample without shifting or dropping anything", () => {
    const whole = new Int16Array([100, -200, 300, -400, 500, -600]);
    const bytes = new Uint8Array(whole.buffer);
    const a = new PlaybackRing(16000), b = new PlaybackRing(16000);
    a.writeBytes(bytes.slice().buffer);
    b.writeBytes(bytes.slice(0, 5).buffer); b.writeBytes(bytes.slice(5).buffer);   // split inside a sample
    const oa = new Float32Array(6), ob = new Float32Array(6);
    a.read(oa); b.read(ob);
    expect(Array.from(ob)).toEqual(Array.from(oa));
    expect(oa[1]).toBeCloseTo(-200 / 32768, 6);
  });
});
