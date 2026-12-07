/**
 * The browser end of `/v1/live`: connects, speaks the framing of `frames.ts`, watches the send
 * buffer and reports what happened. It knows nothing about audio capture or transcript state.
 *
 * Token: it travels in the `Sec-WebSocket-Protocol` list (`ot-live.v1, ot-live.token.<JWS>`), never
 * in the URL, so it appears in no access log (plan 3.4, DV-1). MDN: WebSocket constructor
 * `protocols`, `bufferedAmount`, `binaryType`.
 *
 * Back-pressure: more than 2 s of audio waiting in the socket (64 000 bytes at 32 kB/s) stops
 * the sending for the rest of the session; capture goes on recording locally (`recording_only`).
 */
import {
  SUBPROTOCOL,
  TOKEN_SUBPROTOCOL_PREFIX,
  encodeAudioFrame,
  parseServerFrame,
  startMessage,
  unixMicros,
  type LiveEngineChoice,
} from '$lib/live/frames';
import type { LiveWire, ServerFrame } from '$lib/live/generated/protocol';

export const MAX_BUFFERED_BYTES = 64_000;
const CLOCK_INTERVAL_MS = 10_000;

export interface LiveCloseInfo {
  code: number;
  reason: string;
  /** The server had already sent `ended` or the client had asked to stop. */
  expected: boolean;
}

export interface LiveWsOptions {
  /** Same-origin path (`/engine/<id>/v1/live`) or an absolute ws(s) URL. */
  url: string;
  token: string;
  language: string;
  engine: LiveEngineChoice;
  onFrame: (frame: ServerFrame) => void;
  /** An event type this client does not know: reported, never thrown. */
  onUnknownEvent: (type: string) => void;
  /** A gap in `seq`: events were lost between the engine and here (plan T-1). Called once. */
  onOutOfSync: () => void;
  onInvalidFrame: () => void;
  onOpen: () => void;
  /** The send buffer overflowed: capture continues, sending stopped. */
  onRecordingOnly: () => void;
  onClose: (info: LiveCloseInfo) => void;
}

/** `/engine/x/v1/live` becomes `wss://host/engine/x/v1/live` for the page's own origin. */
export function resolveSocketUrl(
  url: string,
  location: Pick<Location, 'protocol' | 'host'>
): string {
  if (/^wss?:\/\//.test(url)) return url;
  const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${scheme}//${location.host}${url}`;
}

export class LiveWsClient {
  private socket: WebSocket | null = null;
  private clockTimer: ReturnType<typeof setInterval> | null = null;
  private recordingOnly = false;
  private ended = false;
  private stopping = false;
  private lastSeq = 0;
  private outOfSync = false;

  constructor(private readonly options: LiveWsOptions) {}

  get isRecordingOnly(): boolean {
    return this.recordingOnly;
  }

  connect(): void {
    const socket = new WebSocket(resolveSocketUrl(this.options.url, window.location), [
      SUBPROTOCOL,
      TOKEN_SUBPROTOCOL_PREFIX + this.options.token,
    ]);
    socket.binaryType = 'arraybuffer';
    socket.onopen = () => {
      this.sendJson(startMessage(this.options.language, this.options.engine));
      this.sendClock();
      this.clockTimer = setInterval(() => this.sendClock(), CLOCK_INTERVAL_MS);
      this.options.onOpen();
    };
    socket.onmessage = (event: MessageEvent) => {
      if (typeof event.data !== 'string') return;
      this.handleText(event.data);
    };
    socket.onclose = (event: CloseEvent) => {
      this.clearClock();
      this.options.onClose({
        code: event.code,
        reason: event.reason,
        expected: this.ended || this.stopping,
      });
    };
    this.socket = socket;
  }

  /** One PCM frame. Dropped (not queued) once the socket is behind or the session is over. */
  sendAudio(samples: Int16Array, firstSampleIndex: number): void {
    const socket = this.socket;
    if (!socket || socket.readyState !== WebSocket.OPEN || this.recordingOnly || this.stopping)
      return;
    if (socket.bufferedAmount > MAX_BUFFERED_BYTES) {
      this.recordingOnly = true;
      this.options.onRecordingOnly();
      return;
    }
    socket.send(encodeAudioFrame(samples, firstSampleIndex, unixMicros()));
  }

  /** After the user confirmed an identity through the API: tell the engine to pin it. */
  pin(speaker: number, profileUuid: string | null): void {
    this.sendJson({ type: 'pin', speaker, profile_uuid: profileUuid });
  }

  stop(): void {
    this.stopping = true;
    this.sendJson({ type: 'stop' });
  }

  close(code = 1000): void {
    this.stopping = true;
    this.clearClock();
    this.socket?.close(code);
  }

  private handleText(text: string): void {
    const parsed = parseServerFrame(text);
    if (parsed.kind === 'invalid') return this.options.onInvalidFrame();
    if (parsed.kind === 'unknown') return this.options.onUnknownEvent(parsed.type);
    this.checkSequence(parsed.frame.seq);
    if (parsed.frame.type === 'ended') this.ended = true;
    this.options.onFrame(parsed.frame);
  }

  private checkSequence(seq: number): void {
    if (this.lastSeq !== 0 && seq !== this.lastSeq + 1 && !this.outOfSync) {
      this.outOfSync = true;
      this.options.onOutOfSync();
    }
    this.lastSeq = seq;
  }

  private sendClock(): void {
    this.sendJson({ type: 'clock', t0_us: Math.round(unixMicros()) });
  }

  private sendJson(message: LiveWire['client']): void {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(message));
  }

  private clearClock(): void {
    if (this.clockTimer) clearInterval(this.clockTimer);
    this.clockTimer = null;
  }
}
