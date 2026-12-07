import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { rmsLevel, startMicPreview } from '$lib/live/micPreview';

describe('rmsLevel', () => {
  it('is 0 for silence and for an empty block', () => {
    expect(rmsLevel(new Float32Array(128))).toBe(0);
    expect(rmsLevel(new Float32Array(0))).toBe(0);
  });

  it('is the RMS of a square wave', () => {
    expect(rmsLevel(Float32Array.of(0.5, -0.5, 0.5, -0.5))).toBeCloseTo(0.5, 5);
  });

  it('never exceeds 1', () => {
    expect(rmsLevel(Float32Array.of(3, -3))).toBe(1);
  });
});

describe('startMicPreview', () => {
  const stop = vi.fn();
  const close = vi.fn(async () => undefined);
  const stream = { getTracks: () => [{ stop }] } as unknown as MediaStream;
  const level = 0.4;

  beforeEach(() => {
    stop.mockClear();
    close.mockClear();
    vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame'] });
    Object.defineProperty(globalThis.navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => [
          { kind: 'audioinput', deviceId: 'a', label: 'Desk mic' },
          { kind: 'videoinput', deviceId: 'v', label: 'Camera' },
        ]),
      },
    });
    class FakeContext {
      close = close;
      createAnalyser() {
        return {
          fftSize: 0,
          getFloatTimeDomainData: (b: Float32Array) => b.fill(level),
        };
      }
      createMediaStreamSource() {
        return { connect: vi.fn() };
      }
    }
    vi.stubGlobal('AudioContext', FakeContext);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('reports the level each frame and lists labelled input devices only', async () => {
    const onLevel = vi.fn();
    const preview = await startMicPreview('', [], onLevel);
    vi.advanceTimersToNextFrame();
    expect(onLevel).toHaveBeenCalledWith(expect.closeTo(0.4, 5));
    expect(preview.devices.map((d) => d.label)).toEqual(['Desk mic']);
    preview.stop();
  });

  it('stop releases the microphone, closes the context and zeroes the meter', async () => {
    const onLevel = vi.fn();
    const preview = await startMicPreview('', [], onLevel);
    preview.stop();
    expect(stop).toHaveBeenCalledTimes(1);
    expect(close).toHaveBeenCalledTimes(1);
    expect(onLevel).toHaveBeenLastCalledWith(0);
  });
});
