/** Generated test signals (no real mic): sines, noise, speech-like bursts. */
export function sine(freq: number, rate: number, seconds: number, amp = 0.5): Float32Array {
  const n = Math.round(rate * seconds);
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) out[i] = amp * Math.sin((2 * Math.PI * freq * i) / rate);
  return out;
}
export function rms(x: Float32Array, from = 0, to = x.length): number {
  let s = 0;
  for (let i = from; i < to; i++) s += x[i] * x[i];
  return Math.sqrt(s / Math.max(1, to - from));
}
/** Magnitude of the single DFT bin at `freq` (Goertzel-free, small inputs only). */
export function toneMag(x: Float32Array, freq: number, rate: number, from = 0, to = x.length): number {
  let re = 0, im = 0;
  for (let i = from; i < to; i++) { const w = (2 * Math.PI * freq * i) / rate; re += x[i] * Math.cos(w); im -= x[i] * Math.sin(w); }
  return (2 * Math.hypot(re, im)) / (to - from);
}
export function concat(parts: Float32Array[]): Float32Array {
  const out = new Float32Array(parts.reduce((a, p) => a + p.length, 0));
  let o = 0;
  for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}
export function chunks(x: Float32Array, size: number): Float32Array[] {
  const r: Float32Array[] = [];
  for (let i = 0; i < x.length; i += size) r.push(x.subarray(i, Math.min(x.length, i + size)));
  return r;
}
