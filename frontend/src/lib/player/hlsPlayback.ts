/**
 * The HLS lifecycle of one player (`components/VideoPlayer`): attach hls.js at a position,
 * re-attach when the session URL or the element changes, and turn a fatal failure into a
 * transport state or a session re-open (`transport.ts`). The component owns the `transport`
 * value; this reports changes to it.
 */
import type { PlaybackSessionReason } from '$lib/api/mediaUrl';
import { attachHls, type HlsAttachment } from '$lib/player/hlsSource';
import type { HlsFatalKind } from '$lib/player/hlsErrors';
import { createReopenGuard, outcomeOfFatal, type TransportState } from '$lib/player/transport';

export interface HlsPlaybackHandlers {
  setTransport: (transport: TransportState) => void;
  /** The session must be replaced; the owner opens a new one and passes its URL to `attach`. */
  reopen: (reason: PlaybackSessionReason) => void;
}

export function createHlsPlayback({ setTransport, reopen }: HlsPlaybackHandlers) {
  const guard = createReopenGuard();
  let attachment: HlsAttachment | null = null;
  let attachedMedia: HTMLMediaElement | null = null;
  let attachedUrl = '';

  function stop(): void {
    attachment?.destroy();
    attachment = null;
    attachedMedia = null;
    attachedUrl = '';
  }

  function handleFatal(kind: HlsFatalKind): void {
    const outcome = outcomeOfFatal(kind);
    if (outcome.reopen !== null && !guard.tryReopen()) {
      setTransport('unavailable');
      return;
    }
    setTransport(outcome.transport);
    if (outcome.reopen !== null) reopen(outcome.reopen);
  }

  return {
    /** Whether this URL is already playing on this element. */
    isAttachedTo(media: HTMLMediaElement, url: string): boolean {
      return attachment !== null && attachedMedia === media && attachedUrl === url;
    },
    /** Play `url` on `media` from `startAt` seconds, replacing any earlier attachment. */
    attach(media: HTMLMediaElement, url: string, startAt: number): void {
      stop();
      attachedMedia = media;
      attachedUrl = url;
      setTransport('preparing');
      attachment = attachHls(media, url, { startPosition: startAt, onFatal: handleFatal });
    },
    stop,
    /** Playback moved on: the next failure may reopen the session again. */
    progressed(): void {
      guard.rearm();
    },
  };
}
