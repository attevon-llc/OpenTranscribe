/**
 * The setup card's microphone check: opens the chosen input only to show its level, so the user
 * sees that it works (and grants permission) before the session starts. It is released before
 * `LiveCapture` opens the device for real.
 *
 * MDN: AnalyserNode.getFloatTimeDomainData, MediaDevices.enumerateDevices (labels are empty
 * until permission is granted, so the list is read again after the first stream opens).
 */
import { audioContextConstructor, openMicStream, releaseMicStream } from '$lib/audio/micStream';

/** Root-mean-square of a block of float samples, 0..1. */
export function rmsLevel(samples: Float32Array): number {
  if (samples.length === 0) return 0;
  let sum = 0;
  for (const s of samples) sum += s * s;
  return Math.min(1, Math.sqrt(sum / samples.length));
}

export interface MicPreview {
  /** Input devices with their labels (available now that permission is granted). */
  devices: MediaDeviceInfo[];
  stop(): void;
}

export async function startMicPreview(
  deviceId: string,
  knownDevices: readonly MediaDeviceInfo[],
  onLevel: (level: number) => void
): Promise<MicPreview> {
  const stream = await openMicStream(deviceId, knownDevices);
  const Context = audioContextConstructor();
  const context = new Context();
  try {
    const analyser = context.createAnalyser();
    analyser.fftSize = 1024;
    context.createMediaStreamSource(stream).connect(analyser);
    const buffer = new Float32Array(analyser.fftSize);
    let frame = 0;
    const tick = () => {
      analyser.getFloatTimeDomainData(buffer);
      onLevel(rmsLevel(buffer));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);

    const all = await navigator.mediaDevices.enumerateDevices();
    return {
      devices: all.filter((d) => d.kind === 'audioinput'),
      stop() {
        cancelAnimationFrame(frame);
        // close() rejects on a context that is already closed; teardown has nothing to recover.
        void context.close().catch(() => undefined);
        releaseMicStream(stream);
        onLevel(0);
      },
    };
  } catch (error) {
    void context.close().catch(() => undefined);
    releaseMicStream(stream);
    throw error;
  }
}
