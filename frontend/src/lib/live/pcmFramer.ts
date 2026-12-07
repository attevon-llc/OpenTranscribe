/**
 * Float PCM from the Web Audio render thread to the wire's 16-bit frames.
 *
 * Pure (no Web Audio types) so vitest drives it directly; `pcmFramer.worklet.ts` is the thin
 * `AudioWorkletProcessor` around it. The render quantum is 128 sample-frames
 * (MDN: AudioWorkletProcessor.process), so a 40 ms / 640-sample frame needs five of them.
 */

/** 40 ms at 16 kHz (plan 3.4, `frame_ms: 40`). */
export const FRAME_SAMPLES = 640;

export interface PcmFrame {
  /** PCM16 mono samples of this frame. */
  samples: Int16Array;
  /** Index of the first sample in the session, counted in 16 kHz samples from 0. */
  firstSampleIndex: number;
  /** Peak amplitude of the frame in 0..1, for the level meter. */
  level: number;
}

export interface ProcessorOptions {
  /** Samples per frame at 16 kHz; defaults to 640 (40 ms). */
  frameSamples?: number;
  /** Rate the browser actually runs the graph at. */
  inputRate?: number;
}

/** What the processor posts: one message per finished frame, `samples` transferred. */
export interface FrameMessage {
  samples: ArrayBuffer;
  firstSampleIndex: number;
  level: number;
}

/** Float [-1, 1] to PCM16 with clipping; NaN becomes silence. */
export function floatToInt16(input: Float32Array): Int16Array {
  const out = new Int16Array(input.length);
  for (let i = 0; i < input.length; i++) {
    const v = input[i] ?? 0;
    if (Number.isNaN(v)) continue;
    const clipped = Math.max(-1, Math.min(1, v));
    out[i] =
      clipped < 0 ? Math.round(clipped * 32768) : Math.min(32767, Math.round(clipped * 32768));
  }
  return out;
}

function peak(input: Int16Array): number {
  let max = 0;
  for (let i = 0; i < input.length; i++) max = Math.max(max, Math.abs(input[i] ?? 0));
  return Math.min(1, max / 32768);
}

/** Collects PCM16 samples into fixed-size frames numbered by their first sample. */
export class PcmFramer {
  private pending = new Int16Array(0);
  private nextIndex = 0;

  constructor(private readonly frameSamples: number = FRAME_SAMPLES) {}

  /** Adds samples (already at 16 kHz) and returns every frame that is now complete. */
  push(block: Float32Array): PcmFrame[] {
    const merged = new Int16Array(this.pending.length + block.length);
    merged.set(this.pending);
    merged.set(floatToInt16(block), this.pending.length);

    const frames: PcmFrame[] = [];
    let offset = 0;
    while (merged.length - offset >= this.frameSamples) {
      const samples = merged.slice(offset, offset + this.frameSamples);
      frames.push({ samples, firstSampleIndex: this.nextIndex, level: peak(samples) });
      this.nextIndex += this.frameSamples;
      offset += this.frameSamples;
    }
    this.pending = merged.slice(offset);
    return frames;
  }

  /** The partial frame left when capture stops, or null when nothing is pending. */
  flush(): PcmFrame | null {
    if (this.pending.length === 0) return null;
    const samples = this.pending;
    const frame = { samples, firstSampleIndex: this.nextIndex, level: peak(samples) };
    this.nextIndex += samples.length;
    this.pending = new Int16Array(0);
    return frame;
  }
}
