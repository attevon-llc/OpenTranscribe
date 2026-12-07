import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FrameMessage } from '$lib/live/pcmFramer';

vi.mock('$lib/live/workletUrl', () => ({ default: '/_app/immutable/workers/pcmFramer.js' }));

class FakePort {
  onmessage: ((event: { data: FrameMessage }) => void) | null = null;
  emit(data: FrameMessage) {
    this.onmessage?.({ data });
  }
}

class FakeWorkletNode {
  static last: FakeWorkletNode;
  port = new FakePort();
  connect = vi.fn();
  disconnect = vi.fn();
  constructor(
    readonly context: unknown,
    readonly name: string,
    readonly options: { processorOptions: { inputRate: number; frameSamples: number } }
  ) {
    FakeWorkletNode.last = this;
  }
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = [];
  static refuse16k = false;
  static failModule = false;
  sampleRate: number;
  state = 'running';
  audioWorklet = {
    addModule: vi.fn(async () => {
      if (FakeAudioContext.failModule) throw new Error('no module');
    }),
  };
  close = vi.fn(async () => {
    this.state = 'closed';
  });
  resume = vi.fn(async () => undefined);
  constructor(readonly options?: { sampleRate?: number }) {
    this.sampleRate =
      options?.sampleRate && !FakeAudioContext.refuse16k ? options.sampleRate : 48000;
    FakeAudioContext.instances.push(this);
  }
  createMediaStreamSource() {
    return { connect: vi.fn(), disconnect: vi.fn() };
  }
}

class FakeMediaRecorder {
  static last: FakeMediaRecorder;
  static isTypeSupported = () => true;
  state: 'inactive' | 'recording' = 'inactive';
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  startedWith: number | undefined;
  constructor(readonly stream: MediaStream) {
    FakeMediaRecorder.last = this;
  }
  start(timeslice?: number) {
    this.state = 'recording';
    this.startedWith = timeslice;
  }
  stop() {
    this.state = 'inactive';
    this.ondataavailable?.({ data: new Blob(['tail']) });
    setTimeout(() => this.onstop?.(), 0);
  }
}

const track = { stop: vi.fn() };
const stream = { getTracks: () => [track] } as unknown as MediaStream;

beforeEach(() => {
  FakeAudioContext.instances = [];
  FakeAudioContext.refuse16k = false;
  FakeAudioContext.failModule = false;
  track.stop.mockClear();
  Object.defineProperty(globalThis.navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: vi.fn(async () => stream) },
  });
  vi.stubGlobal('AudioContext', FakeAudioContext);
  vi.stubGlobal('AudioWorkletNode', FakeWorkletNode);
  vi.stubGlobal('MediaRecorder', FakeMediaRecorder);
});

afterEach(() => vi.unstubAllGlobals());

const frameMessage = (index: number, level = 0.5): FrameMessage => ({
  samples: new Int16Array(640).buffer,
  firstSampleIndex: index,
  level,
});

describe('LiveCapture', () => {
  it('asks the browser for a 16 kHz context and loads the worklet from the built URL', async () => {
    const { LiveCapture } = await import('$lib/live/capture');
    await LiveCapture.start({ deviceId: '', devices: [], onFrame: vi.fn(), onLevel: vi.fn() });
    expect(FakeAudioContext.instances[0]?.options).toEqual({ sampleRate: 16000 });
    expect(FakeAudioContext.instances[0]?.audioWorklet.addModule).toHaveBeenCalledWith(
      '/_app/immutable/workers/pcmFramer.js'
    );
    expect(FakeWorkletNode.last.options.processorOptions).toEqual({
      frameSamples: 640,
      inputRate: 16000,
    });
  });

  it('tells the worklet the real rate when the browser would not give 16 kHz', async () => {
    FakeAudioContext.refuse16k = true;
    const { LiveCapture } = await import('$lib/live/capture');
    await LiveCapture.start({ deviceId: '', devices: [], onFrame: vi.fn(), onLevel: vi.fn() });
    expect(FakeWorkletNode.last.options.processorOptions.inputRate).toBe(48000);
  });

  it('falls back to a default-rate context when a 16 kHz graph cannot be connected', async () => {
    const connectFailure = new DOMException('different sample-rate', 'NotSupportedError');
    const original = FakeAudioContext.prototype.createMediaStreamSource;
    let calls = 0;
    FakeAudioContext.prototype.createMediaStreamSource = vi.fn(() => {
      if (calls++ === 0) throw connectFailure;
      return { connect: vi.fn(), disconnect: vi.fn() };
    });
    try {
      const { LiveCapture } = await import('$lib/live/capture');
      await LiveCapture.start({ deviceId: '', devices: [], onFrame: vi.fn(), onLevel: vi.fn() });
      expect(FakeAudioContext.instances).toHaveLength(2);
      expect(FakeAudioContext.instances[0]?.close).toHaveBeenCalled();
      expect(FakeAudioContext.instances[1]?.options).toBeUndefined();
    } finally {
      FakeAudioContext.prototype.createMediaStreamSource = original;
    }
  });

  it('hands every worklet frame to the caller with its sample index and the level', async () => {
    const { LiveCapture } = await import('$lib/live/capture');
    const onFrame = vi.fn();
    const onLevel = vi.fn();
    await LiveCapture.start({ deviceId: '', devices: [], onFrame, onLevel });
    FakeWorkletNode.last.port.emit(frameMessage(0, 0.25));
    FakeWorkletNode.last.port.emit(frameMessage(640, 0.75));
    expect(onFrame.mock.calls.map(([f]) => f.firstSampleIndex)).toEqual([0, 640]);
    expect(onFrame.mock.calls[0]?.[0].samples).toBeInstanceOf(Int16Array);
    expect(onLevel.mock.calls.map(([l]) => l)).toEqual([0.25, 0.75]);
  });

  it('asks for mono audio with echo cancellation on and noise suppression and gain control off', async () => {
    const { LiveCapture } = await import('$lib/live/capture');
    await LiveCapture.start({ deviceId: '', devices: [], onFrame: vi.fn(), onLevel: vi.fn() });
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledWith({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: false,
        autoGainControl: false,
      },
    });
  });

  it('records a local backup of the same stream with a timeslice', async () => {
    const { LiveCapture } = await import('$lib/live/capture');
    await LiveCapture.start({ deviceId: '', devices: [], onFrame: vi.fn(), onLevel: vi.fn() });
    expect(FakeMediaRecorder.last.stream).toBe(stream);
    expect(FakeMediaRecorder.last.startedWith).toBeGreaterThan(0);
  });

  it('stop releases the microphone, closes the context and returns the backup', async () => {
    const { LiveCapture } = await import('$lib/live/capture');
    const capture = await LiveCapture.start({
      deviceId: '',
      devices: [],
      onFrame: vi.fn(),
      onLevel: vi.fn(),
    });
    const backup = await capture.stop();
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0]?.close).toHaveBeenCalled();
    expect(backup).toBeInstanceOf(Blob);
    expect(backup?.size).toBeGreaterThan(0);
  });

  it('stop is safe to call twice', async () => {
    const { LiveCapture } = await import('$lib/live/capture');
    const capture = await LiveCapture.start({
      deviceId: '',
      devices: [],
      onFrame: vi.fn(),
      onLevel: vi.fn(),
    });
    await capture.stop();
    await expect(capture.stop()).resolves.toBeNull();
    expect(track.stop).toHaveBeenCalledTimes(1);
  });

  it('releases the microphone when the worklet cannot be loaded', async () => {
    FakeAudioContext.failModule = true;
    const { LiveCapture } = await import('$lib/live/capture');
    await expect(
      LiveCapture.start({ deviceId: '', devices: [], onFrame: vi.fn(), onLevel: vi.fn() })
    ).rejects.toThrow('no module');
    expect(track.stop).toHaveBeenCalledTimes(1);
    expect(FakeAudioContext.instances[0]?.close).toHaveBeenCalled();
  });
});
