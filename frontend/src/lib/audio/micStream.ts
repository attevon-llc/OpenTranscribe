/**
 * The one place that asks the browser for the microphone and gives it back.
 *
 * Both recorders (`$stores/live/recording`, the file recorder, and `$lib/live/capture`, the live
 * transcription capture) open the device through here so the constraint rules and the hardware
 * release exist once.
 *
 * MDN: MediaDevices.getUserMedia, MediaStreamTrack.stop, AudioContext.
 */

type WebkitWindow = Window & { webkitAudioContext?: typeof AudioContext };

/**
 * `getUserMedia` constraints for the chosen input.
 *
 * A device id that is no longer in `devices` (unplugged since it was picked) falls back to the
 * browser's default input instead of failing with `OverconstrainedError`.
 */
export function buildAudioConstraints(
  selectedDeviceId: string,
  devices: readonly MediaDeviceInfo[],
  extra: MediaTrackConstraints = {}
): MediaStreamConstraints {
  const stillPresent = devices.some((device) => device.deviceId === selectedDeviceId);
  const pinned = stillPresent && selectedDeviceId.trim() !== '';
  const audio: MediaTrackConstraints = pinned ? { deviceId: selectedDeviceId, ...extra } : extra;
  return { audio: Object.keys(audio).length > 0 ? audio : true };
}

/** Opens the microphone. A refusal (`NotAllowedError`, `NotFoundError`) rejects unchanged. */
export function openMicStream(
  selectedDeviceId: string,
  devices: readonly MediaDeviceInfo[],
  extra: MediaTrackConstraints = {}
): Promise<MediaStream> {
  return navigator.mediaDevices.getUserMedia(
    buildAudioConstraints(selectedDeviceId, devices, extra)
  );
}

/** Stops every track so the browser's recording indicator goes dark. */
export function releaseMicStream(stream: MediaStream | null): void {
  stream?.getTracks().forEach((track) => track.stop());
}

/** `AudioContext`, or the prefixed constructor of older Safari. */
export function audioContextConstructor(): typeof AudioContext {
  return window.AudioContext || (window as WebkitWindow).webkitAudioContext!;
}
