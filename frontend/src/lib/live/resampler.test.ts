import { describe, expect, it } from 'vitest';
import { StreamResampler } from '$lib/live/resampler';

const OUT_RATE = 16000;

function tone(rate: number, hz: number, seconds: number): Float32Array {
  const out = new Float32Array(Math.round(rate * seconds));
  for (let i = 0; i < out.length; i++) out[i] = 0.8 * Math.sin((2 * Math.PI * hz * i) / rate);
  return out;
}

/** Resamples a whole signal in 128-sample quanta, as the worklet would. */
function run(input: Float32Array, rate: number): Float32Array {
  const resampler = new StreamResampler(rate, OUT_RATE);
  const parts: Float32Array[] = [];
  for (let at = 0; at < input.length; at += 128)
    parts.push(resampler.process(input.subarray(at, at + 128)));
  const out = new Float32Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) {
    out.set(p, o);
    o += p.length;
  }
  return out;
}

function rms(x: Float32Array, skip: number): number {
  let sum = 0;
  for (let i = skip; i < x.length - skip; i++) sum += (x[i] ?? 0) ** 2;
  return Math.sqrt(sum / (x.length - 2 * skip));
}

const db = (ratio: number) => 20 * Math.log10(ratio);

// A quarter second is ~4000 output samples; the filter ramp is ~140 input samples and the
// rms drops 400 output samples at each end, so the measured stretch is steady state.
const SWEEP_SECONDS = 0.25;

describe('StreamResampler', () => {
  // The filter needs half its length of look-ahead, so the last few milliseconds stay unread.
  it.each([48000, 44100, 32000, 96000])('produces ~16 kHz worth of samples from %i Hz', (rate) => {
    const out = run(tone(rate, 440, 1), rate);
    expect(OUT_RATE - out.length).toBeGreaterThanOrEqual(0);
    expect(OUT_RATE - out.length).toBeLessThan(0.005 * OUT_RATE);
  });

  it('keeps a passband tone at unity gain', () => {
    const out = run(tone(48000, 1000, 1), 48000);
    const reference = 0.8 / Math.SQRT2;
    expect(db(rms(out, 400) / reference)).toBeGreaterThan(-0.2);
    expect(db(rms(out, 400) / reference)).toBeLessThan(0.2);
  });

  it('is exact for chunking: any quantum split gives the same samples', () => {
    const input = tone(44100, 700, 0.3);
    const whole = new StreamResampler(44100, OUT_RATE).process(input);
    const split = run(input, 44100);
    expect(Array.from(split.subarray(0, whole.length))).toEqual(
      Array.from(whole.subarray(0, split.length))
    );
  });

  // A 48 kHz sweep: every tone above the 8 kHz Nyquist of the output must come out
  // at least 60 dB below a passband tone, or it folds into the speech band.
  it.each([8200, 9000, 10500, 12000, 14000, 16000, 17500, 20000, 23000])(
    'rejects %i Hz from a 48 kHz source by at least 60 dB',
    (hz) => {
      const reference = rms(run(tone(48000, 1000, SWEEP_SECONDS), 48000), 400);
      const aliased = rms(run(tone(48000, hz, SWEEP_SECONDS), 48000), 400);
      expect(db(aliased / reference)).toBeLessThan(-60);
    }
  );

  it('rejects the same band from 44.1 kHz', () => {
    const reference = rms(run(tone(44100, 1000, SWEEP_SECONDS), 44100), 400);
    for (const hz of [8200, 10000, 15000, 20000]) {
      expect(db(rms(run(tone(44100, hz, SWEEP_SECONDS), 44100), 400) / reference)).toBeLessThan(
        -60
      );
    }
  });

  it('refuses a source slower than the target', () => {
    expect(() => new StreamResampler(8000, OUT_RATE)).toThrow(RangeError);
  });
});
