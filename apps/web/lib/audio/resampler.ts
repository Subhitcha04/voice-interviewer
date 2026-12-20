/** Streaming band-limited resampler (windowed sinc). Any rate -> any rate; chunking never changes the output.
 *  Down-sampling low-passes below the NEW Nyquist first, so 48 -> 16 kHz does not fold >8 kHz into the speech band. */
const HALF_TAPS = 16;            // input samples either side (scaled up when down-sampling)
const PHASES = 512;              // fractional positions in the precomputed filter table (error is far below 16-bit noise)

function kernel(x: number): number {            // Blackman-windowed sinc on |x| < half-width
  return x === 0 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x);
}

export class StreamResampler {
  private readonly step: number;                 // input samples per output sample
  private readonly cutoff: number;               // fraction of the input band kept
  private readonly half: number;
  private buf = new Float32Array(0);
  private base = 0;                              // absolute input index of buf[0]
  private nOut = 0;
  private readonly identity: boolean;
  private readonly taps: number;                 // filter length in input samples
  private readonly table: Float32Array;          // PHASES+1 rows of `taps` weights, computed ONCE (this used to be 3 trig calls per tap per output
                                                 // sample, ~11 ms per 200 ms of speech on the audio thread: a missed render deadline = crackle)

  constructor(inRate: number, outRate: number) {
    this.identity = inRate === outRate;
    this.step = inRate / outRate;
    this.cutoff = Math.min(1, outRate / inRate) * 0.95;
    this.half = Math.ceil(HALF_TAPS / this.cutoff);
    this.taps = 2 * this.half + 1;
    this.table = new Float32Array((PHASES + 1) * this.taps);
    for (let p = 0; p <= PHASES; p++) {          // row p = fractional offset p/PHASES; tap j = input index (floor(t) - half + j)
      const frac = p / PHASES;
      for (let j = 0; j < this.taps; j++) {
        const d = j - this.half - frac;          // (i - t) for t = floor(t) + frac
        const w = 0.42 + 0.5 * Math.cos((Math.PI * d) / (this.half + 1)) + 0.08 * Math.cos((2 * Math.PI * d) / (this.half + 1));
        this.table[p * this.taps + j] = kernel(d * this.cutoff) * w * this.cutoff;
      }
    }
  }

  reset(): void { this.buf = new Float32Array(0); this.base = 0; this.nOut = 0; }

  push(input: Float32Array): Float32Array {
    if (this.identity) return input.slice();
    const merged = new Float32Array(this.buf.length + input.length);
    merged.set(this.buf); merged.set(input, this.buf.length);
    this.buf = merged;
    const nMax = Math.ceil((this.base + this.buf.length - this.nOut * this.step) / this.step) + 2;
    const out = new Float32Array(Math.max(0, nMax));
    let k = 0;
    const end = this.base + this.buf.length;     // exclusive absolute index
    for (;;) {
      const t = this.nOut * this.step;
      const f = Math.floor(t);
      if (f + this.half >= end) break;           // need input we have not received yet
      const row = Math.round((t - f) * PHASES) * this.taps;
      const first = f - this.half;               // absolute input index of tap 0
      let acc = 0;
      for (let j = 0; j < this.taps; j++) {
        const i = first + j;
        if (i < 0) continue;                     // before the stream: silence
        acc += this.buf[i - this.base] * this.table[row + j];
      }
      out[k++] = acc;
      this.nOut++;
    }
    const keepFrom = Math.max(this.base, Math.floor(this.nOut * this.step) - this.half);   // = the first tap the next output reads
    if (keepFrom > this.base) { this.buf = this.buf.slice(keepFrom - this.base); this.base = keepFrom; }
    return out.slice(0, k);
  }
}
