/**
 * Runs one live session: microphone, session API, socket and the `liveSession` store.
 *
 * Order matters. The microphone opens FIRST, because the permission prompt can take as long as
 * the user likes and the live token lives only 60 s (plan 3.3); the session is minted after, and
 * audio captured while the socket is still connecting waits in a short queue so the first sample
 * the engine sees is sample 0.
 */
import axios from 'axios';
import {
  LiveApi,
  describeLiveFailure,
  type LiveEngineChoice,
  type VoiceprintConsent,
} from '$lib/api/live';
import { LiveCapture, type CaptureFrame } from '$lib/live/capture';
import { LiveWsClient } from '$lib/live/wsClient';
import { currentLiveSession, dispatchLive, type LiveFailure } from '$stores/live/liveSession';

export interface StartLiveRequest {
  language: string;
  engine: LiveEngineChoice;
  voiceprintConsent: VoiceprintConsent;
  title?: string;
  collectionUuids?: string[];
  deviceId: string;
  devices: readonly MediaDeviceInfo[];
}

/** 4 s of 40 ms frames: more than a socket handshake needs, bounded if it never opens. */
const MAX_QUEUED_FRAMES = 100;
/** How long to wait for the engine's `ended` after `stop` before closing the socket. */
const STOP_GRACE_MS = 10_000;

let capture: LiveCapture | null = null;
let socket: LiveWsClient | null = null;
let queued: CaptureFrame[] = [];
let socketOpen = false;
let stopTimer: ReturnType<typeof setTimeout> | null = null;

function failureForMicrophone(error: unknown): LiveFailure {
  const name = error instanceof DOMException ? error.name : '';
  if (name === 'NotAllowedError' || name === 'SecurityError') return { kind: 'microphone_denied' };
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return { kind: 'no_microphone' };
  return { kind: 'unknown' };
}

function failureForApi(error: unknown): LiveFailure {
  if (!axios.isAxiosError(error)) return { kind: 'unknown' };
  const failure = describeLiveFailure(error);
  switch (failure.status) {
    case 403:
      return { kind: 'refused', code: failure.code };
    case 409:
      return { kind: 'session_cap' };
    case 422:
      return { kind: 'engine_not_offered' };
    case 503:
      return { kind: 'no_slot', retryAfterS: failure.retryAfterS };
    default:
      return { kind: 'unknown' };
  }
}

function onCaptureFrame(frame: CaptureFrame): void {
  if (socketOpen && socket) {
    socket.sendAudio(frame.samples, frame.firstSampleIndex);
    return;
  }
  queued.push(frame);
  if (queued.length > MAX_QUEUED_FRAMES) queued.shift();
}

async function stopCapture(keepBackup: boolean): Promise<void> {
  const active = capture;
  capture = null;
  if (!active) return;
  const backup = await active.stop();
  // Once part of the server's copy is lost, the browser's recording is the only complete one.
  if ((keepBackup || currentLiveSession().archiveLost) && backup)
    dispatchLive({ type: 'backup_ready', backup });
}

function clearStopTimer(): void {
  if (stopTimer) clearTimeout(stopTimer);
  stopTimer = null;
}

function teardownSocket(): void {
  clearStopTimer();
  socket = null;
  socketOpen = false;
  queued = [];
}

function connectSocket(
  request: StartLiveRequest,
  session: { ws_url: string; token: string }
): void {
  const client = new LiveWsClient({
    url: session.ws_url,
    token: session.token,
    language: request.language,
    engine: request.engine,
    onOpen: () => {
      socketOpen = true;
      for (const frame of queued) client.sendAudio(frame.samples, frame.firstSampleIndex);
      queued = [];
    },
    onFrame: (frame) => {
      dispatchLive({ type: 'frame', frame });
      if (frame.type === 'ended') void stopCapture(false);
      if (frame.type === 'busy') void stopCapture(false);
      if (frame.type === 'error' && frame.fatal) void stopCapture(true);
    },
    onUnknownEvent: () => undefined,
    onOutOfSync: () => dispatchLive({ type: 'out_of_sync' }),
    onInvalidFrame: () => undefined,
    onRecordingOnly: () => dispatchLive({ type: 'recording_only' }),
    onClose: ({ code, expected }) => {
      // An unexpected close keeps the local recording: the page offers to upload it.
      void stopCapture(!expected).then(() =>
        dispatchLive({ type: 'socket_closed', code, expected })
      );
      teardownSocket();
    },
  });
  socket = client;
  client.connect();
}

/** Starts a session: microphone, API, socket. Every failure ends in the store's `error` phase. */
export async function startLive(request: StartLiveRequest): Promise<void> {
  dispatchLive({ type: 'start_requested' });
  if (currentLiveSession().phase !== 'requesting') return;

  try {
    capture = await LiveCapture.start({
      deviceId: request.deviceId,
      devices: request.devices,
      onFrame: onCaptureFrame,
      onLevel: (level) => dispatchLive({ type: 'level', level }),
    });
  } catch (error) {
    dispatchLive({ type: 'failed', failure: failureForMicrophone(error) });
    return;
  }

  try {
    const session = await LiveApi.createSession({
      title: request.title ?? null,
      language: request.language,
      engine: request.engine,
      voiceprint_consent: request.voiceprintConsent,
      collection_uuids: request.collectionUuids ?? [],
    });
    dispatchLive({ type: 'session_created', session });
    connectSocket(request, session);
  } catch (error) {
    await stopCapture(false);
    dispatchLive({ type: 'failed', failure: failureForApi(error) });
  }
}

/** The user pressed stop: tell the engine, stop the microphone, wait for `ended`. */
export async function stopLive(): Promise<void> {
  dispatchLive({ type: 'stop_requested' });
  if (currentLiveSession().phase !== 'ending') return;
  socket?.stop();
  stopTimer = setTimeout(() => socket?.close(), STOP_GRACE_MS);
  await stopCapture(false);
}

/** The user confirmed who a speaker is: remember it, and tell the engine to pin it. */
export function confirmSpeaker(speaker: number, profileUuid: string): void {
  dispatchLive({ type: 'identity_confirmed', speaker, profileUuid });
  socket?.pin(speaker, profileUuid);
}

export function dismissSpeakerSuggestion(speaker: number, profileUuid: string): void {
  dispatchLive({ type: 'suggestion_dismissed', speaker, profileUuid });
}

/** Leave a finished or failed session and release everything it still holds. */
export async function resetLive(): Promise<void> {
  socket?.close();
  teardownSocket();
  await stopCapture(false);
  dispatchLive({ type: 'reset' });
}
