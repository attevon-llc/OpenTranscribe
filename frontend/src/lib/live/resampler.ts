/**
 * Streaming windowed-sinc resampler (Kaiser window) for the fallback path where the browser
 * will not give the capture graph a 16 kHz `AudioContext` (MDN: AudioContext() `sampleRate`
 * option; Firefox and old Safari cannot always honour it for a hardware device).
 *
 * Why not hand it to the browser: the graph then runs at the device rate (44.1 or 48 kHz) and
 * the worklet must convert. Why this and not linear interpolation: linear interpolation folds
 * everything above 8 kHz into the speech band (the test sweep measures it).
 *
 * Design: low-pass at 0.475 * outRate with a transition band of 0.05 * outRate; Kaiser beta
 * 7.857 and a length from Kaiser's formula give about 80 dB of stopband rejection (Kaiser,
 * "Nonrecursive digital filter design using the I0-sinh window function", 1974; the
 * formulas are in Oppenheim and Schafer, Discrete-Time Signal Processing, 3rd ed., 7.5.3).
 * The rational ratio is reduced by its gcd and the filter is tabulated per output phase, so
 * the render thread does only multiply-adds.
 */

const STOPBAND_DB = 80;
const KAISER_BETA = 0.1102 * (STOPBAND_DB - 8.7);

function bessel0(x: number): number {
  let sum = 1;
  let term = 1;
  for (let k = 1; k < 40; k++) {
    term *= (x / (2 * k)) ** 2;
    sum += term;
    if (term < 1e-12 * sum) break;
  }
  return sum;
}

function gcd(a: number, b: number): number {
  return b === 0 ? a : gcd(b, a % b);
}

export class StreamResampler {
  private readonly up: number;
  private readonly down: number;
  private readonly half: number;
  private readonly table: Float32Array[];
  /** Input samples not yet fully consumed, starting at absolute input index `base`. */
  private history = new Float32Array(0);
  private base = 0;
  private outputIndex = 0;

  constructor(inRate: number, outRate: number) {
    if (inRate < outRate) throw new RangeError('StreamResampler only reduces the rate');
    const divisor = gcd(inRate, outRate);
    this.up = outRate / divisor;
    this.down = inRate / divisor;

    const cutoff = (0.475 * outRate) / inRate; // cycles per input sample
    const transition = (0.05 * outRate) / inRate;
    const length = Math.ceil((STOPBAND_DB - 7.95) / (14.36 * transition));
    this.half = Math.ceil(length / 2);

    const norm = bessel0(KAISER_BETA);
    this.table = [];
    for (let phase = 0; phase < this.up; phase++) {
      const frac = phase / this.up;
      const row = new Float32Array(2 * this.half);
      let sum = 0;
      for (let j = 0; j < row.length; j++) {
        const t = frac + this.half - 1 - j;
        const window =
          bessel0(KAISER_BETA * Math.sqrt(Math.max(0, 1 - (t / this.half) ** 2))) / norm;
        const x = 2 * Math.PI * cutoff * t;
        const sinc = t === 0 ? 1 : Math.sin(x) / x;
        row[j] = 2 * cutoff * sinc * window;
        sum += row[j] ?? 0;
      }
      for (let j = 0; j < row.length; j++) row[j] = (row[j] ?? 0) / sum;
      this.table.push(row);
    }
  }

  /** Converts a block; returns the output samples that are now computable. */
  process(block: Float32Array): Float32Array {
    const input = new Float32Array(this.history.length + block.length);
    input.set(this.history);
    input.set(block, this.history.length);
    const end = this.base + input.length;

    const out: number[] = [];
    for (;;) {
      const position = this.outputIndex * this.down; // in 1/up input samples
      const anchor = Math.floor(position / this.up);
      const row = this.table[position % this.up];
      const first = anchor - this.half + 1;
      if (!row || anchor + this.half >= end) break;
      let acc = 0;
      for (let j = 0; j < row.length; j++) {
        const at = first + j - this.base;
        if (at >= 0) acc += (input[at] ?? 0) * (row[j] ?? 0);
      }
      out.push(acc);
      this.outputIndex++;
    }

    const keepFrom = Math.max(
      0,
      Math.floor((this.outputIndex * this.down) / this.up) - this.half + 1 - this.base
    );
    this.history = input.slice(keepFrom);
    this.base += keepFrom;
    return Float32Array.from(out);
  }
}
