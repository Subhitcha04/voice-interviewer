/** Float32 -> PCM16 LE, re-framed to exactly 1,024 bytes (512 samples, 32 ms @ 16 kHz): Gnani's STT frame size. */
export const FRAME_SAMPLES = 512;
export const FRAME_BYTES = FRAME_SAMPLES * 2;

export function floatToInt16(x: Float32Array): Int16Array {
  const o = new Int16Array(x.length);
  for (let i = 0; i < x.length; i++) {
    const v = x[i];
    if (Number.isNaN(v)) { o[i] = 0; continue; }
    const s = Math.round(v * 32768);
    o[i] = s > 32767 ? 32767 : s < -32768 ? -32768 : s;
  }
  return o;
}

export interface Frame { bytes: Uint8Array; rmsDb: number }

export class Framer {
  private pending = new Int16Array(0);

  push(x: Float32Array): Frame[] {
    const add = floatToInt16(x);
    const all = new Int16Array(this.pending.length + add.length);
    all.set(this.pending); all.set(add, this.pending.length);
    const frames: Frame[] = [];
    let o = 0;
    for (; o + FRAME_SAMPLES <= all.length; o += FRAME_SAMPLES) {
      const s = all.slice(o, o + FRAME_SAMPLES);
      const bytes = new Uint8Array(FRAME_BYTES);
      const dv = new DataView(bytes.buffer);
      let e = 0;
      for (let i = 0; i < FRAME_SAMPLES; i++) { dv.setInt16(i * 2, s[i], true); e += (s[i] / 32768) ** 2; }
      const rms = Math.sqrt(e / FRAME_SAMPLES);
      frames.push({ bytes, rmsDb: rms < 1e-6 ? -120 : 20 * Math.log10(rms) });
    }
    this.pending = all.slice(o);
    return frames;
  }
}
