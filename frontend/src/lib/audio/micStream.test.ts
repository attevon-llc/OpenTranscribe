import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  audioContextConstructor,
  buildAudioConstraints,
  openMicStream,
  releaseMicStream,
} from '$lib/audio/micStream';

function device(deviceId: string): MediaDeviceInfo {
  return { deviceId, kind: 'audioinput' } as MediaDeviceInfo;
}

describe('buildAudioConstraints', () => {
  it('pins a selected device that is still plugged in', () => {
    const constraints = buildAudioConstraints('mic-2', [device('mic-1'), device('mic-2')]);
    expect(constraints).toEqual({ audio: { deviceId: 'mic-2' } });
  });

  it('falls back to the default device when the selection has disappeared', () => {
    expect(buildAudioConstraints('gone', [device('mic-1')])).toEqual({ audio: true });
  });

  it('falls back to the default device for an empty or blank selection', () => {
    expect(buildAudioConstraints('', [device('mic-1')])).toEqual({ audio: true });
    expect(buildAudioConstraints('   ', [device('   ')])).toEqual({ audio: true });
  });

  it('merges caller constraints with the pinned device', () => {
    const constraints = buildAudioConstraints('mic-1', [device('mic-1')], { channelCount: 1 });
    expect(constraints).toEqual({ audio: { deviceId: 'mic-1', channelCount: 1 } });
  });

  it('turns the default-device fallback into an object when extras are given', () => {
    expect(buildAudioConstraints('', [], { channelCount: 1 })).toEqual({
      audio: { channelCount: 1 },
    });
  });
});

describe('openMicStream', () => {
  const getUserMedia = vi.fn();

  beforeEach(() => {
    getUserMedia.mockReset();
    Object.defineProperty(globalThis.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia },
    });
  });

  afterEach(() => vi.restoreAllMocks());

  it('asks the browser for exactly the built constraints', async () => {
    const stream = { getTracks: () => [] } as unknown as MediaStream;
    getUserMedia.mockResolvedValue(stream);
    await expect(openMicStream('mic-1', [device('mic-1')])).resolves.toBe(stream);
    expect(getUserMedia).toHaveBeenCalledWith({ audio: { deviceId: 'mic-1' } });
  });

  it('lets a refusal reach the caller unchanged', async () => {
    const denied = new DOMException('denied', 'NotAllowedError');
    getUserMedia.mockRejectedValue(denied);
    await expect(openMicStream('', [])).rejects.toBe(denied);
  });
});

describe('releaseMicStream', () => {
  it('stops every track', () => {
    const stops = [vi.fn(), vi.fn()];
    const stream = { getTracks: () => stops.map((stop) => ({ stop })) } as unknown as MediaStream;
    releaseMicStream(stream);
    stops.forEach((stop) => expect(stop).toHaveBeenCalledTimes(1));
  });

  it('accepts a missing stream', () => {
    expect(releaseMicStream(null)).toBeUndefined();
  });
});

describe('audioContextConstructor', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('prefers the standard constructor', () => {
    class Standard {}
    vi.stubGlobal('AudioContext', Standard);
    expect(audioContextConstructor()).toBe(Standard);
  });

  it('uses the webkit-prefixed one on older Safari', () => {
    class Webkit {}
    vi.stubGlobal('AudioContext', undefined);
    (window as unknown as { webkitAudioContext: unknown }).webkitAudioContext = Webkit;
    expect(audioContextConstructor()).toBe(Webkit);
    delete (window as unknown as { webkitAudioContext?: unknown }).webkitAudioContext;
  });
});
