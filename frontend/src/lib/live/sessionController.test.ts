import axios from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import { FakeWebSocket, installFakeWebSocket, restoreWebSocket } from '$testMocks/fakeWebSocket';
import type { LiveSessionCreated } from '$lib/api/live';
import type { CaptureFrame, LiveCaptureOptions } from '$lib/live/capture';

const createSession = vi.fn();
vi.mock('$lib/api/live', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/live')>()),
  LiveApi: { createSession: (...args: unknown[]) => createSession(...args) },
}));

const captureStop = vi.fn();
const captureStart = vi.fn();
vi.mock('$lib/live/capture', () => ({
  LiveCapture: { start: (...args: unknown[]) => captureStart(...args) },
}));

const created: LiveSessionCreated = {
  session_uuid: 's-1',
  file_uuid: 'f-1',
  ws_url: '/engine/e/v1/live',
  subprotocol: 'ot-live.v1',
  token: 'jws.token.value',
  token_expires_at: '2026-12-06T12:00:00Z',
  engine_id: 'e',
  engines_available: ['parakeet'],
  identity_display: 'name_unconfirmed',
  captions: 'live',
  max_duration_s: 7200,
};

const request = {
  language: 'en',
  engine: 'auto' as const,
  voiceprintConsent: 'declined' as const,
  deviceId: '',
  devices: [],
};

let capturedOptions: LiveCaptureOptions;
const frame = (i: number): CaptureFrame => ({
  samples: new Int16Array(640),
  firstSampleIndex: i * 640,
});

async function load() {
  const controller = await import('$lib/live/sessionController');
  const store = await import('$stores/live/liveSession');
  return { ...controller, ...store };
}

function apiFailure(status: number, data: unknown, headers: Record<string, string> = {}) {
  return new axios.AxiosError('x', String(status), undefined, undefined, {
    status,
    data,
    headers,
    statusText: '',
    config: { headers: new axios.AxiosHeaders() },
  });
}

const serverReady = {
  type: 'ready',
  seq: 1,
  t: 0,
  session_uuid: 's-1',
  engine: 'parakeet',
  engine_reason: 'requested',
  model: 'm',
  tick_ms: 160,
  commit_policy: 'local_agreement2',
  latency_class: 'medium',
  voiceprints: 'ready',
  identity_display: 'name_unconfirmed',
  captions: 'live',
  limits: { max_s: 7200, max_frame_ms: 200, send_buffer_ms: 2000 },
};

beforeEach(() => {
  vi.resetModules();
  installFakeWebSocket();
  createSession.mockReset().mockResolvedValue(created);
  captureStop.mockReset().mockResolvedValue(new Blob(['backup']));
  captureStart.mockReset().mockImplementation(async (options: LiveCaptureOptions) => {
    capturedOptions = options;
    return { stop: captureStop };
  });
});
afterEach(() => {
  restoreWebSocket();
  vi.useRealTimers();
});

describe('startLive', () => {
  it('opens the microphone before it asks the API for a session', async () => {
    const order: string[] = [];
    captureStart.mockImplementation(async () => {
      order.push('microphone');
      return { stop: captureStop };
    });
    createSession.mockImplementation(async () => {
      order.push('session');
      return created;
    });
    const { startLive } = await load();
    await startLive(request);
    expect(order).toEqual(['microphone', 'session']);
  });

  it('sends the session fields to the API', async () => {
    const { startLive } = await load();
    await startLive({
      ...request,
      language: 'de',
      engine: 'whisper',
      voiceprintConsent: 'granted',
    });
    expect(createSession).toHaveBeenCalledWith({
      title: null,
      language: 'de',
      engine: 'whisper',
      voiceprint_consent: 'granted',
      collection_uuids: [],
    });
  });

  it('connects to the minted ws_url with the token in the subprotocol', async () => {
    const { startLive, liveSession } = await load();
    await startLive(request);
    const socket = FakeWebSocket.latest();
    expect(socket.url).toMatch(/\/engine\/e\/v1\/live$/);
    expect(socket.protocols).toContain('ot-live.token.jws.token.value');
    expect(get(liveSession).phase).toBe('connecting');
  });

  it('holds audio captured before the socket opened and sends it first, in order', async () => {
    const { startLive } = await load();
    await startLive(request);
    capturedOptions.onFrame(frame(0));
    capturedOptions.onFrame(frame(1));
    const socket = FakeWebSocket.latest();
    expect(socket.sentBinary).toHaveLength(0);
    socket.simulateOpen();
    capturedOptions.onFrame(frame(2));
    const indexes = socket.sentBinary.map((b) => Number(new DataView(b).getBigUint64(4, true)));
    expect(indexes).toEqual([0, 640, 1280]);
  });

  it('goes live on ready and feeds the transcript', async () => {
    const { startLive, liveSession } = await load();
    await startLive(request);
    const socket = FakeWebSocket.latest();
    socket.simulateOpen();
    socket.deliver(serverReady);
    socket.deliver({
      type: 'final',
      seq: 2,
      t: 1,
      utt: 1,
      idx: 0,
      words: [{ w: 'hi', start: 0, end: 0.3, conf: 1 }],
      speaker: null,
      eou: false,
    });
    expect(get(liveSession).phase).toBe('live');
    expect(get(liveSession).transcript.utterances[0]?.committed).toHaveLength(1);
  });

  it('a refused microphone ends in error and never calls the API', async () => {
    captureStart.mockRejectedValue(new DOMException('no', 'NotAllowedError'));
    const { startLive, liveSession } = await load();
    await startLive(request);
    expect(createSession).not.toHaveBeenCalled();
    expect(get(liveSession).failure).toEqual({ kind: 'microphone_denied' });
  });

  it('a missing microphone is reported as such', async () => {
    captureStart.mockRejectedValue(new DOMException('none', 'NotFoundError'));
    const { startLive, liveSession } = await load();
    await startLive(request);
    expect(get(liveSession).failure).toEqual({ kind: 'no_microphone' });
  });

  it.each([
    [
      403,
      { detail: { code: 'live_disabled', message: 'x' } },
      {},
      { kind: 'refused', code: 'live_disabled' },
    ],
    [409, { detail: { code: 'session_cap', message: 'x' } }, {}, { kind: 'session_cap' }],
    [
      422,
      { detail: { code: 'engine_not_offered', message: 'x' } },
      {},
      { kind: 'engine_not_offered' },
    ],
    [
      503,
      { detail: { code: 'no_slot', message: 'x' } },
      { 'retry-after': '30' },
      { kind: 'no_slot', retryAfterS: 30 },
    ],
  ])(
    'maps API status %i to a failure and releases the microphone',
    async (status, data, headers, expected) => {
      createSession.mockRejectedValue(apiFailure(status, data, headers));
      const { startLive, liveSession } = await load();
      await startLive(request);
      expect(get(liveSession).failure).toEqual(expected);
      expect(captureStop).toHaveBeenCalledTimes(1);
    }
  );
});

describe('during the session', () => {
  async function liveNow() {
    const api = await load();
    await api.startLive(request);
    const socket = FakeWebSocket.latest();
    socket.simulateOpen();
    socket.deliver(serverReady);
    return { ...api, socket };
  }

  it('an unexpected close keeps the local backup and reports socket_lost', async () => {
    const { liveSession, socket } = await liveNow();
    socket.simulateServerClose(1006, 'gone');
    await vi.waitFor(() => expect(get(liveSession).phase).toBe('error'));
    expect(get(liveSession).failure).toEqual({ kind: 'socket_lost', code: 1006 });
    expect(get(liveSession).backup).toBeInstanceOf(Blob);
  });

  it('stop tells the engine, releases the microphone and refines on ended', async () => {
    const { stopLive, liveSession, socket } = await liveNow();
    await stopLive();
    expect(JSON.parse(socket.sent.at(-1) as string)).toEqual({ type: 'stop' });
    expect(captureStop).toHaveBeenCalledTimes(1);
    expect(get(liveSession).phase).toBe('ending');
    socket.deliver({
      type: 'ended',
      seq: 9,
      t: 5,
      reason: 'client_stop',
      duration_s: 5,
      file_uuid: 'f-1',
      final_words: 3,
    });
    expect(get(liveSession).phase).toBe('refining');
    expect(get(liveSession).backup).toBeNull();
  });

  it('closes the socket when the engine never answers stop', async () => {
    vi.useFakeTimers();
    const { stopLive, socket } = await liveNow();
    await stopLive();
    expect(socket.closedWith).toBeNull();
    vi.advanceTimersByTime(10_000);
    expect(socket.closedWith?.[0]).toBe(1000);
  });

  it('a server-side end (max duration) releases the microphone', async () => {
    const { socket } = await liveNow();
    socket.deliver({
      type: 'ended',
      seq: 9,
      t: 7200,
      reason: 'max_duration',
      duration_s: 7200,
      file_uuid: 'f-1',
      final_words: 3,
    });
    await vi.waitFor(() => expect(captureStop).toHaveBeenCalledTimes(1));
  });

  it('confirming an identity pins it on the socket and records it', async () => {
    const { confirmSpeaker, liveSession, socket } = await liveNow();
    socket.deliver({ type: 'speaker', seq: 2, t: 1, speaker: 1, first_heard: 0 });
    confirmSpeaker(1, 'p-1');
    expect(JSON.parse(socket.sent.at(-1) as string)).toEqual({
      type: 'pin',
      speaker: 1,
      profile_uuid: 'p-1',
    });
    expect(get(liveSession).pendingIdentities).toEqual([{ speaker: 1, profileUuid: 'p-1' }]);
  });

  it('a gap in the event sequence marks the transcript out of sync and keeps recording', async () => {
    const { liveSession, socket } = await liveNow();
    socket.deliver({ type: 'speaker', seq: 5, t: 1, speaker: 1, first_heard: 0 });
    expect(get(liveSession).transcript.outOfSync).toBe(true);
    expect(get(liveSession).phase).toBe('live');
    expect(captureStop).not.toHaveBeenCalled();
  });

  it('forwards the capture level to the store', async () => {
    const { liveSession } = await liveNow();
    capturedOptions.onLevel(0.6);
    expect(get(liveSession).level).toBe(0.6);
  });

  it('reset closes the socket and returns to idle', async () => {
    const { resetLive, liveSession, socket } = await liveNow();
    await resetLive();
    expect(socket.closedWith?.[0]).toBe(1000);
    expect(get(liveSession).phase).toBe('idle');
  });
});
