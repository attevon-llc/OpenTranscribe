/**
 * Wire encoding for `/v1/live` (plan 3.4): the 20-byte binary audio header, the client text
 * frames, and a total parser for server text frames.
 *
 * Every shape comes from `generated/protocol.d.ts`; the only hand-written part is the binary
 * header, which JSON Schema cannot describe.
 */
import type { LiveWire, ServerFrame } from '$lib/live/generated/protocol';

type ClientMsg = LiveWire['client'];

/** What the user can ask `start` for (the engine may resolve `auto` to another). */
export type LiveEngineChoice = Extract<ClientMsg, { type: 'start' }>['engine'];

export const SUBPROTOCOL = 'ot-live.v1';
export const TOKEN_SUBPROTOCOL_PREFIX = 'ot-live.token.';
const AUDIO_HEADER_BYTES = 20;
const KIND_AUDIO = 1;
const VERSION = 1;

/** `start` as the plan fixes it: 16 kHz mono PCM16 in 40 ms frames, 160 ms of look-ahead. */
export function startMessage(language: string, engine: LiveEngineChoice): ClientMsg {
  return {
    type: 'start',
    v: 1,
    language,
    engine,
    lookahead_ms: 160,
    sample_rate: 16000,
    format: 'pcm_s16le',
    frame_ms: 40,
  };
}

/** Header (u8 kind, u8 version, u16 flags, u64 first_sample_index, u64 send_unix_us) + PCM16 LE. */
export function encodeAudioFrame(
  samples: Int16Array,
  firstSampleIndex: number,
  sendUnixUs: number
): ArrayBuffer {
  const buffer = new ArrayBuffer(AUDIO_HEADER_BYTES + samples.length * 2);
  const view = new DataView(buffer);
  view.setUint8(0, KIND_AUDIO);
  view.setUint8(1, VERSION);
  view.setUint16(2, 0, true);
  view.setBigUint64(4, BigInt(firstSampleIndex), true);
  view.setBigUint64(12, BigInt(Math.round(sendUnixUs)), true);
  // Explicit little-endian writes: an Int16Array view would follow the platform's byte order.
  for (let i = 0; i < samples.length; i++) {
    view.setInt16(AUDIO_HEADER_BYTES + i * 2, samples[i] ?? 0, true);
  }
  return buffer;
}

/** Wall-clock microseconds since the Unix epoch with sub-millisecond resolution. */
export const unixMicros = (): number => (performance.timeOrigin + performance.now()) * 1000;

/** Every `type` the schema defines; the `Record` stops compiling when a new one is added. */
const SERVER_TYPES: Record<ServerFrame['type'], true> = {
  ready: true,
  partial: true,
  final: true,
  turn: true,
  speaker: true,
  speaker_relabel: true,
  speaker_identity: true,
  speaker_suggestion: true,
  speaker_identity_withdrawn: true,
  voiceprints: true,
  degraded: true,
  recovered: true,
  clock: true,
  busy: true,
  error: true,
  ended: true,
};

export type ParsedServerFrame =
  | { kind: 'frame'; frame: ServerFrame }
  | { kind: 'unknown'; type: string }
  | { kind: 'invalid' };

function isKnownType(type: unknown): type is ServerFrame['type'] {
  return typeof type === 'string' && Object.hasOwn(SERVER_TYPES, type);
}

/** A server text frame: the typed frame, an unknown event type, or garbage. Never throws. */
export function parseServerFrame(text: string): ParsedServerFrame {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return { kind: 'invalid' };
  }
  if (typeof value !== 'object' || value === null) return { kind: 'invalid' };
  const record = value as Record<string, unknown>;
  if (typeof record.type !== 'string') return { kind: 'invalid' };
  if (!isKnownType(record.type)) return { kind: 'unknown', type: record.type };
  if (typeof record.seq !== 'number' || typeof record.t !== 'number') return { kind: 'invalid' };
  return { kind: 'frame', frame: value as ServerFrame };
}
