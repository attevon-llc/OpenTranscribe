/**
 * The player's transport states and what each failure does about them, in one place.
 *
 * `TransportState` is the playback plan's name set (`docs/design/v080_media_playback_plan.md`
 * section 8). `lib/player/playerStatus.ts` maps it to the overlay copy (live and media UX plan
 * section 5.7); the two plans agree on these names, the playback plan wins on a clash.
 *
 * - `ready`: playing, or nothing in flight.
 * - `preparing`: a session is being opened or packaged, until the first `canplay`.
 * - `busy`: the server has no free transcode slot; the user retries.
 * - `unavailable`: this file cannot be played here; the download stays.
 */
import type { HlsFatalKind } from '$lib/player/hlsErrors';
import type { PlaybackDelivery, PlaybackMode, PlaybackSessionReason } from '$lib/api/mediaUrl';

export type TransportState = 'ready' | 'preparing' | 'busy' | 'unavailable';

export interface FatalOutcome {
  transport: TransportState;
  /** The `reason` for re-opening the session, or null when the failure is final. */
  reopen: PlaybackSessionReason | null;
}

/** What a fatal HLS failure does. A 404 is an expired or revoked token: open a new session. */
export function outcomeOfFatal(kind: HlsFatalKind): FatalOutcome {
  switch (kind) {
    case 'busy':
      return { transport: 'busy', reopen: null };
    case 'network':
      return { transport: 'preparing', reopen: 'expired' };
    case 'media':
      return { transport: 'preparing', reopen: 'media_error' };
    case 'unsupported':
      return { transport: 'unavailable', reopen: null };
  }
}

/**
 * Bounds re-opening to one attempt per stretch without progress, so a stream that fails the
 * moment it starts ends in `unavailable` instead of looping. `rearm()` re-arms it.
 */
export function createReopenGuard() {
  let spent = false;
  return {
    tryReopen(): boolean {
      if (spent) return false;
      spent = true;
      return true;
    },
    /** Playback progressed (or a new file began): the next failure may reopen again. */
    rearm(): void {
      spent = false;
    },
  };
}

/** `MediaError.MEDIA_ERR_DECODE` and `MEDIA_ERR_SRC_NOT_SUPPORTED`. */
const DIRECT_FAILURE_CODES = new Set([3, 4]);

/**
 * Whether a `<video>` error means the direct original cannot play in this browser, so a session
 * should take over (`reason: media_error`). Only an original served progressively qualifies;
 * the caller allows it once per file view.
 */
export function directPlayFailed(
  stream: { delivery: PlaybackDelivery; playbackMode: PlaybackMode | null },
  errorCode: number | undefined
): boolean {
  const direct =
    stream.delivery === 'progressive' &&
    (stream.playbackMode === null || stream.playbackMode === 'original');
  return direct && errorCode !== undefined && DIRECT_FAILURE_CODES.has(errorCode);
}
