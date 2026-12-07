/**
 * Microphone to 16 kHz PCM16 frames, plus a local backup of the same stream.
 *
 * Graph: getUserMedia stream -> MediaStreamAudioSourceNode -> AudioWorkletNode (`pcm-framer`).
 * The context is created at 16 kHz so the browser does the resampling (plan DV-12); when it
 * will not (Firefox and older Safari cannot always connect a device to a context of another
 * rate), the worklet's own windowed-sinc resampler converts from the context's real rate.
 * A `MediaRecorder` on the SAME stream keeps the backup the user can upload if the socket
 * is lost (`POST /api/live/sessions/{uuid}/recover`).
 *
 * MDN: AudioContext() constructor (`sampleRate`), AudioWorklet.addModule, AudioWorkletNode,
 * MediaRecorder.start(timeslice), MediaDevices.getUserMedia.
 */
import { audioContextConstructor, openMicStream, releaseMicStream } from '$lib/audio/micStream';
import { FRAME_SAMPLES, type FrameMessage, type ProcessorOptions } from '$lib/live/pcmFramer';
import workletUrl from '$lib/live/workletUrl';

export const CAPTURE_RATE = 16000;
/**
 * Set explicitly so what the browser does to the audio is not a default that differs per browser
 * (plan F-3): echo cancellation on (speakers and a microphone in one room), noise suppression
 * and automatic gain off (they distort speech for ASR and diarization). MDN: MediaTrackConstraints.
 */
export const MIC_CONSTRAINTS: MediaTrackConstraints = {
  channelCount: 1,
  echoCancellation: true,
  noiseSuppression: false,
  autoGainControl: false,
};
const BACKUP_TIMESLICE_MS = 1000;
const BACKUP_BITS_PER_SECOND = 64000;
const BACKUP_MIME = 'audio/webm;codecs=opus';

export interface CaptureFrame {
  samples: Int16Array;
  /** Index of the first sample of this frame in the session, in 16 kHz samples. */
  firstSampleIndex: number;
}

export interface LiveCaptureOptions {
  deviceId: string;
  devices: readonly MediaDeviceInfo[];
  onFrame: (frame: CaptureFrame) => void;
  /** Peak level of the latest frame, 0..1. */
  onLevel: (level: number) => void;
}

interface Graph {
  context: AudioContext;
  source: MediaStreamAudioSourceNode;
}

async function closeQuietly(context: AudioContext): Promise<void> {
  // close() rejects on a context that is already closed; teardown has nothing to recover.
  await context.close().catch(() => undefined);
}

/** A 16 kHz graph when the browser allows it, else one at the device's own rate. */
function openGraph(stream: MediaStream): Graph {
  const Context = audioContextConstructor();
  try {
    const context = new Context({ sampleRate: CAPTURE_RATE });
    try {
      return { context, source: context.createMediaStreamSource(stream) };
    } catch (error) {
      void closeQuietly(context);
      throw error;
    }
  } catch {
    const context = new Context();
    return { context, source: context.createMediaStreamSource(stream) };
  }
}

function startBackup(stream: MediaStream, chunks: Blob[]): MediaRecorder {
  // Safari records MP4/AAC and refuses the WebM type: take the browser's default there.
  const recorder = new MediaRecorder(stream, {
    ...(MediaRecorder.isTypeSupported(BACKUP_MIME) ? { mimeType: BACKUP_MIME } : {}),
    audioBitsPerSecond: BACKUP_BITS_PER_SECOND,
  });
  recorder.ondataavailable = (event) => {
    if (event.data.size > 0) chunks.push(event.data);
  };
  recorder.start(BACKUP_TIMESLICE_MS);
  return recorder;
}

export class LiveCapture {
  private stopped = false;

  private constructor(
    private readonly stream: MediaStream,
    private readonly graph: Graph,
    private readonly node: AudioWorkletNode,
    private readonly recorder: MediaRecorder,
    private readonly chunks: Blob[]
  ) {}

  /** Opens the microphone and starts framing; a failure leaves the device released. */
  static async start(options: LiveCaptureOptions): Promise<LiveCapture> {
    const stream = await openMicStream(options.deviceId, options.devices, MIC_CONSTRAINTS);
    let graph: Graph | null = null;
    try {
      graph = openGraph(stream);
      if (graph.context.state === 'suspended') await graph.context.resume();
      await graph.context.audioWorklet.addModule(workletUrl);

      const processorOptions: ProcessorOptions = {
        frameSamples: FRAME_SAMPLES,
        inputRate: graph.context.sampleRate,
      };
      const node = new AudioWorkletNode(graph.context, 'pcm-framer', {
        numberOfInputs: 1,
        numberOfOutputs: 0,
        channelCount: 1,
        channelCountMode: 'explicit',
        processorOptions,
      });
      node.port.onmessage = (event: MessageEvent<FrameMessage>) => {
        const { samples, firstSampleIndex, level } = event.data;
        options.onLevel(level);
        options.onFrame({ samples: new Int16Array(samples), firstSampleIndex });
      };
      graph.source.connect(node);

      const chunks: Blob[] = [];
      const recorder = startBackup(stream, chunks);
      return new LiveCapture(stream, graph, node, recorder, chunks);
    } catch (error) {
      if (graph) await closeQuietly(graph.context);
      releaseMicStream(stream);
      throw error;
    }
  }

  /** Stops capture, releases the microphone and returns the local backup (null if already stopped). */
  async stop(): Promise<Blob | null> {
    if (this.stopped) return null;
    this.stopped = true;

    const finished = new Promise<void>((resolve) => {
      if (this.recorder.state === 'inactive') return resolve();
      this.recorder.onstop = () => resolve();
      this.recorder.stop();
    });
    this.graph.source.disconnect();
    this.node.port.onmessage = null;
    await finished;
    await closeQuietly(this.graph.context);
    releaseMicStream(this.stream);
    return new Blob(this.chunks, { type: this.recorder.mimeType || 'audio/webm' });
  }
}
