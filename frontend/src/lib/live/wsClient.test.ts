import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FakeWebSocket, installFakeWebSocket, restoreWebSocket } from '$testMocks/fakeWebSocket';
import { MAX_BUFFERED_BYTES, LiveWsClient, resolveSocketUrl } from '$lib/live/wsClient';

const TOKEN = 'eyJhbGciOiJFZERTQSJ9.payload.signature';

function setup(overrides: Partial<ConstructorParameters<typeof LiveWsClient>[0]> = {}) {
  const handlers = {
    onFrame: vi.fn(),
    onUnknownEvent: vi.fn(),
    onOutOfSync: vi.fn(),
    onInvalidFrame: vi.fn(),
    onOpen: vi.fn(),
    onRecordingOnly: vi.fn(),
    onClose: vi.fn(),
  };
  const client = new LiveWsClient({
    url: '/engine/e1/v1/live',
    token: TOKEN,
    language: 'en',
    engine: 'auto',
    ...handlers,
    ...overrides,
  });
  client.connect();
  return { client, socket: FakeWebSocket.latest(), ...handlers };
}

const pcm = (n = 640) => new Int16Array(n).fill(1000);

beforeEach(() => installFakeWebSocket());
afterEach(() => {
  restoreWebSocket();
  vi.useRealTimers();
});

describe('connecting', () => {
  it('sends the token in the subprotocol list and never in the URL', () => {
    const { socket } = setup();
    expect(socket.protocols).toEqual(['ot-live.v1', `ot-live.token.${TOKEN}`]);
    expect(socket.url).not.toContain(TOKEN);
    expect(socket.url).not.toContain('token');
  });

  it('turns the same-origin path into a ws URL on the page host', () => {
    expect(resolveSocketUrl('/engine/e/v1/live', { protocol: 'https:', host: 'ot.example' })).toBe(
      'wss://ot.example/engine/e/v1/live'
    );
    expect(
      resolveSocketUrl('/engine/e/v1/live', { protocol: 'http:', host: 'localhost:5173' })
    ).toBe('ws://localhost:5173/engine/e/v1/live');
  });

  it('asks for binary frames as ArrayBuffer', () => {
    expect(setup().socket.binaryType).toBe('arraybuffer');
  });

  it('opens with start, then clock', () => {
    const { socket, onOpen } = setup({ language: 'de', engine: 'parakeet' });
    socket.simulateOpen();
    const [start, clock] = socket.sent.map((s) => JSON.parse(s));
    expect(start).toEqual({
      type: 'start',
      v: 1,
      language: 'de',
      engine: 'parakeet',
      lookahead_ms: 160,
      sample_rate: 16000,
      format: 'pcm_s16le',
      frame_ms: 40,
    });
    expect(clock.type).toBe('clock');
    expect(typeof clock.t0_us).toBe('number');
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it('repeats clock every 10 seconds until closed', () => {
    vi.useFakeTimers();
    const { socket } = setup();
    socket.simulateOpen();
    vi.advanceTimersByTime(20_000);
    expect(socket.sent.filter((s) => JSON.parse(s).type === 'clock')).toHaveLength(3);
    socket.simulateServerClose();
    vi.advanceTimersByTime(30_000);
    expect(socket.sent.filter((s) => JSON.parse(s).type === 'clock')).toHaveLength(3);
  });
});

describe('audio frames', () => {
  it('prefixes the 20-byte header and writes PCM little-endian', () => {
    const { client, socket } = setup();
    socket.simulateOpen();
    client.sendAudio(Int16Array.of(1, -2, 258), 1280);
    const frame = socket.sentBinary[0];
    expect(frame?.byteLength).toBe(20 + 6);
    const view = new DataView(frame as ArrayBuffer);
    expect(view.getUint8(0)).toBe(1); // kind
    expect(view.getUint8(1)).toBe(1); // version
    expect(view.getUint16(2, true)).toBe(0); // flags
    expect(view.getBigUint64(4, true)).toBe(1280n); // first_sample_index
    expect(view.getBigUint64(12, true)).toBeGreaterThan(1_700_000_000_000_000n); // send_unix_us
    expect([view.getInt16(20, true), view.getInt16(22, true), view.getInt16(24, true)]).toEqual([
      1, -2, 258,
    ]);
    expect(Array.from(new Uint8Array(frame as ArrayBuffer).slice(24, 26))).toEqual([2, 1]);
  });

  it('keeps the first sample index continuous as given', () => {
    const { client, socket } = setup();
    socket.simulateOpen();
    client.sendAudio(pcm(), 0);
    client.sendAudio(pcm(), 640);
    const indexes = socket.sentBinary.map((b) => Number(new DataView(b).getBigUint64(4, true)));
    expect(indexes).toEqual([0, 640]);
  });

  it('does not send before the socket is open', () => {
    const { client, socket } = setup();
    client.sendAudio(pcm(), 0);
    expect(socket.sentBinary).toHaveLength(0);
  });

  it('over 2 s of unsent audio it switches to recording_only and stops sending', () => {
    const { client, socket, onRecordingOnly } = setup();
    socket.simulateOpen();
    client.sendAudio(pcm(), 0);
    socket.bufferedAmount = MAX_BUFFERED_BYTES + 1;
    client.sendAudio(pcm(), 640);
    expect(onRecordingOnly).toHaveBeenCalledTimes(1);
    expect(client.isRecordingOnly).toBe(true);
    // the buffer drains, but the session stays recording-only
    socket.bufferedAmount = 0;
    client.sendAudio(pcm(), 1280);
    client.sendAudio(pcm(), 1920);
    expect(socket.sentBinary).toHaveLength(1);
    expect(onRecordingOnly).toHaveBeenCalledTimes(1);
  });

  it('exactly at the limit still sends', () => {
    const { client, socket } = setup();
    socket.simulateOpen();
    socket.bufferedAmount = MAX_BUFFERED_BYTES;
    client.sendAudio(pcm(), 0);
    expect(socket.sentBinary).toHaveLength(1);
  });

  it('stops sending audio after stop()', () => {
    const { client, socket } = setup();
    socket.simulateOpen();
    client.stop();
    client.sendAudio(pcm(), 0);
    expect(socket.sentBinary).toHaveLength(0);
    expect(JSON.parse(socket.sent.at(-1) as string)).toEqual({ type: 'stop' });
  });
});

describe('server events', () => {
  it('passes a busy event on with its retry_after_ms', () => {
    const { socket, onFrame } = setup();
    socket.simulateOpen();
    socket.deliver({ type: 'busy', seq: 1, t: 0, reason: 'live_slots', retry_after_ms: 4000 });
    expect(onFrame).toHaveBeenCalledWith(
      expect.objectContaining({ type: 'busy', retry_after_ms: 4000, reason: 'live_slots' })
    );
  });

  it('reports an unknown event type instead of throwing', () => {
    const { socket, onFrame, onUnknownEvent } = setup();
    socket.simulateOpen();
    expect(() => socket.deliver({ type: 'hologram', seq: 1, t: 0 })).not.toThrow();
    expect(onUnknownEvent).toHaveBeenCalledWith('hologram');
    expect(onFrame).not.toHaveBeenCalled();
  });

  it('reports garbage and frames without a sequence number as invalid', () => {
    const { socket, onFrame, onInvalidFrame } = setup();
    socket.simulateOpen();
    socket.onmessage?.({ data: 'not json {' });
    socket.onmessage?.({ data: '[1,2]' });
    socket.deliver({ type: 'speaker', speaker: 1, first_heard: 0 });
    expect(onInvalidFrame).toHaveBeenCalledTimes(3);
    expect(onFrame).not.toHaveBeenCalled();
  });

  it('ignores binary frames from the server', () => {
    const { socket, onFrame, onInvalidFrame } = setup();
    socket.simulateOpen();
    socket.onmessage?.({ data: new ArrayBuffer(4) });
    expect(onFrame).not.toHaveBeenCalled();
    expect(onInvalidFrame).not.toHaveBeenCalled();
  });
});

describe('sequence (plan T-1)', () => {
  const speaker = (seq: number) => ({ type: 'speaker', seq, t: seq, speaker: 1, first_heard: 0 });

  it('reports a gap in seq once, and keeps delivering frames', () => {
    const { socket, onFrame, onOutOfSync } = setup();
    socket.simulateOpen();
    socket.deliver(speaker(1));
    socket.deliver(speaker(2));
    expect(onOutOfSync).not.toHaveBeenCalled();
    socket.deliver(speaker(5));
    socket.deliver(speaker(9));
    expect(onOutOfSync).toHaveBeenCalledTimes(1);
    expect(onFrame).toHaveBeenCalledTimes(4);
  });

  it('does not call a first frame with a high seq a gap', () => {
    const { socket, onOutOfSync } = setup();
    socket.simulateOpen();
    socket.deliver(speaker(7));
    expect(onOutOfSync).not.toHaveBeenCalled();
  });
});

describe('closing', () => {
  it('a close after the ended event is expected', () => {
    const { socket, onClose } = setup();
    socket.simulateOpen();
    socket.deliver({
      type: 'ended',
      seq: 1,
      t: 1,
      reason: 'client_stop',
      duration_s: 1,
      file_uuid: 'f',
      final_words: 1,
    });
    socket.close(1000);
    expect(onClose).toHaveBeenCalledWith({ code: 1000, reason: '', expected: true });
  });

  it('a close the user asked for is expected', () => {
    const { client, socket, onClose } = setup();
    socket.simulateOpen();
    client.stop();
    socket.close(1000);
    expect(onClose.mock.calls[0]?.[0].expected).toBe(true);
  });

  it('a dropped connection is not', () => {
    const { socket, onClose } = setup();
    socket.simulateOpen();
    socket.simulateServerClose(1006, 'abnormal');
    expect(onClose).toHaveBeenCalledWith({ code: 1006, reason: 'abnormal', expected: false });
  });

  it('pin goes out as a text frame', () => {
    const { client, socket } = setup();
    socket.simulateOpen();
    client.pin(2, 'p-uuid');
    expect(JSON.parse(socket.sent.at(-1) as string)).toEqual({
      type: 'pin',
      speaker: 2,
      profile_uuid: 'p-uuid',
    });
  });
});
