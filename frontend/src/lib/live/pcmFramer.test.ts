import { describe, expect, it } from 'vitest';
import { FRAME_SAMPLES, PcmFramer, floatToInt16 } from '$lib/live/pcmFramer';

const QUANTUM = 128;

function quanta(count: number, value: (i: number) => number): Float32Array[] {
  const out: Float32Array[] = [];
  let n = 0;
  for (let q = 0; q < count; q++) {
    const block = new Float32Array(QUANTUM);
    for (let i = 0; i < QUANTUM; i++) block[i] = value(n++);
    out.push(block);
  }
  return out;
}

describe('floatToInt16', () => {
  it('clips at plus and minus full scale instead of wrapping', () => {
    const out = floatToInt16(Float32Array.of(1, 1.5, 100, -1, -1.5, -100, 0));
    expect(Array.from(out)).toEqual([32767, 32767, 32767, -32768, -32768, -32768, 0]);
  });

  it('maps the open interval linearly', () => {
    const out = floatToInt16(Float32Array.of(0.5, -0.5));
    expect(out[0]).toBe(16384);
    expect(out[1]).toBe(-16384);
  });

  it('turns NaN into silence', () => {
    expect(floatToInt16(Float32Array.of(Number.NaN))[0]).toBe(0);
  });
});

describe('PcmFramer', () => {
  it('is 640 samples (40 ms at 16 kHz), five render quanta', () => {
    expect(FRAME_SAMPLES).toBe(640);
  });

  it('assembles exact 640-sample frames from 128-sample quanta', () => {
    const framer = new PcmFramer(FRAME_SAMPLES);
    const frames = quanta(15, () => 0.25).flatMap((block) => framer.push(block));
    // 15 quanta = 1920 samples = exactly three frames
    expect(frames.map((f) => f.samples.length)).toEqual([640, 640, 640]);
  });

  it.each([64, 256, 100, 1])('assembles exact frames from %i-sample blocks', (size) => {
    const framer = new PcmFramer(FRAME_SAMPLES);
    const ramp = Float32Array.from({ length: 3200 }, (_, i) => (i % 1000) / 2000);
    const frames = [];
    for (let at = 0; at < ramp.length; at += size)
      frames.push(...framer.push(ramp.subarray(at, at + size)));
    expect(frames.map((f) => f.samples.length)).toEqual([640, 640, 640, 640, 640]);
    expect(frames.map((f) => f.firstSampleIndex)).toEqual([0, 640, 1280, 1920, 2560]);
    expect(frames.flatMap((f) => Array.from(f.samples))).toEqual(Array.from(floatToInt16(ramp)));
  });

  it('copes with a block size that changes between calls', () => {
    const framer = new PcmFramer(FRAME_SAMPLES);
    const sizes = [128, 64, 256, 128, 7, 1000, 128, 512, 600];
    const total = sizes.reduce((a, b) => a + b, 0);
    const ramp = Float32Array.from({ length: total }, (_, i) => ((i * 7) % 1000) / 2000);
    const frames = [];
    let at = 0;
    for (const size of sizes) {
      frames.push(...framer.push(ramp.subarray(at, at + size)));
      at += size;
    }
    const tail = framer.flush();
    const all = [...frames, ...(tail ? [tail] : [])];
    expect(all.flatMap((f) => Array.from(f.samples))).toEqual(Array.from(floatToInt16(ramp)));
    expect(all.map((f) => f.firstSampleIndex)).toEqual(all.map((_, i) => i * 640));
  });

  it('keeps first_sample_index continuous across frames', () => {
    const framer = new PcmFramer(FRAME_SAMPLES);
    const frames = quanta(23, () => 0).flatMap((block) => framer.push(block));
    expect(frames.map((f) => f.firstSampleIndex)).toEqual([0, 640, 1280, 1920]);
  });

  it('carries the remainder of a quantum into the next frame without losing a sample', () => {
    const framer = new PcmFramer(FRAME_SAMPLES);
    const ramp = quanta(10, (i) => (i % 2000) / 4000); // 1280 samples
    const frames = ramp.flatMap((block) => framer.push(block));
    const flat = frames.flatMap((f) => Array.from(f.samples));
    const expected = ramp.flatMap((block) => Array.from(floatToInt16(block)));
    expect(flat).toEqual(expected);
  });

  it('flush returns the partial tail with its true index', () => {
    const framer = new PcmFramer(FRAME_SAMPLES);
    quanta(6, () => 0.1).forEach((block) => framer.push(block)); // 768 = 640 + 128
    const tail = framer.flush();
    expect(tail?.firstSampleIndex).toBe(640);
    expect(tail?.samples.length).toBe(128);
    expect(framer.flush()).toBeNull();
  });

  it('reports the loudness of each frame in 0..1', () => {
    const framer = new PcmFramer(FRAME_SAMPLES);
    const frames = quanta(10, () => 0.5).flatMap((block) => framer.push(block));
    expect(frames[0]?.level).toBeCloseTo(0.5, 2);
    const silent = new PcmFramer(FRAME_SAMPLES);
    const quiet = quanta(5, () => 0).flatMap((block) => silent.push(block));
    expect(quiet[0]?.level).toBe(0);
  });
});
