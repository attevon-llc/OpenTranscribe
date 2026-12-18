/**
 * The file-detail player's media URL: a short-lived presigned URL (MinIO-signed, 5 minutes
 * by default) or an HLS playback-session playlist, plus a refresher that re-issues it before it
 * expires during long playback.
 *
 * The browser's own codec check lives here too: the server's route can only be demoted from
 * direct play (`$lib/player/capabilities`), by opening a playback session.
 */
import {
  clearMediaUrlCache,
  createUrlRefresher,
  getCachedUrlInfo,
  getMediaStreamUrl,
  MediaPreparingError,
  openPlaybackSession,
  PlaybackBusyError,
  type PlaybackDelivery,
  type PlaybackMode,
  type PlaybackSessionReason,
  type CachedUrlInfo,
} from '$lib/api/mediaUrl';
import { cannotDecodeStream, cannotPlay } from '$lib/player/capabilities';
import type { TransportState } from '$lib/player/transport';

export interface MediaStreamTarget {
  url: string;
  /**
   * What the URL serves, which can differ from the upload: a converted copy of audio no
   * browser decodes, or only the audio track of a video no browser shows. The player picks
   * `<audio>` vs `<video>` from it, so the page sets it before the URL.
   */
  contentType: string;
  playbackMode: PlaybackMode | null;
  /**
   * Set (with an empty `url`) while the redacted copy renders. `forced` is the administrator's
   * mask, which blocks playback; otherwise the reader's own opt-in may play the original.
   */
  preparing: { forced: boolean } | null;
  /** `hls`: `url` is a playlist the player attaches hls.js to, with no `<source>`. */
  delivery: PlaybackDelivery;
}

/** No stream yet: the page's value before `setup` resolves, and after a file that cannot be shown. */
export const EMPTY_STREAM: MediaStreamTarget = {
  url: '',
  contentType: '',
  playbackMode: null,
  delivery: 'progressive',
  preparing: null,
};

/**
 * @param onRefresh Receives each refreshed URL (the page assigns it to the player).
 */
export function createMediaStream(onRefresh: (url: string) => void) {
  let urlRefresher: { stop: () => void } | null = null;

  function stop(): void {
    if (urlRefresher) {
      urlRefresher.stop();
      urlRefresher = null;
    }
  }

  /** Describe the cached `url` and start refreshing it on its real expiry. */
  function targetFor(fileId: string, url: string, info: CachedUrlInfo | null) {
    // Refresh on the URL's real expiry (MEDIA_URL_EXPIRE_SECONDS) rather than a hardcoded
    // interval — avoids needlessly re-fetching and re-setting the video src mid-playback.
    const expiresIn = info ? Math.max(60, Math.floor((info.expiresAt - Date.now()) / 1000)) : 300;
    urlRefresher = createUrlRefresher(fileId, onRefresh, expiresIn);

    return {
      url,
      contentType: info?.contentType ?? '',
      playbackMode: info?.playback ?? null,
      delivery: info?.delivery ?? 'progressive',
      preparing: null,
    } satisfies MediaStreamTarget;
  }

  /**
   * Resolve the stream URL for `fileId` and (re)start its refresher. Rejects when the media
   * is unavailable (or `PlaybackBusyError` when a needed HLS session has no free slot); the
   * previous refresher is stopped either way.
   * @param fileId - The file whose stream to resolve.
   * @param keepCached First load only. The only cached entry can then be the gallery's hover
   *   prefetch (seconds old, and `getMediaStreamUrl` already refuses one near expiry);
   *   clearing it made a second identical request.
   * @param redact false plays the original (the owner's audited reveal), which the page offers
   *   only while the reader's own redacted copy is still rendering.
   */
  async function open(
    fileId: string,
    keepCached = false,
    redact = true
  ): Promise<MediaStreamTarget> {
    stop();
    if (!keepCached) clearMediaUrlCache(fileId);

    let url: string;
    try {
      url = await getMediaStreamUrl(fileId, 'video', { redact });
    } catch (error) {
      if (error instanceof MediaPreparingError) {
        return {
          url: '',
          contentType: '',
          playbackMode: null,
          delivery: 'progressive',
          preparing: { forced: error.forced },
        };
      }
      throw error;
    }
    const info = getCachedUrlInfo(fileId, 'video');
    const directPlay = info?.delivery === 'progressive' && info.playback === 'original';
    if (directPlay && cannotPlay(info.mime)) {
      return reopen(fileId, 'client_codec');
    }
    // A remuxed session streams the original's own picture: ask for the transcode instead when
    // this browser has no decoder for it.
    const remuxed = info?.delivery === 'hls' && info.playback === 'remuxed';
    if (remuxed && cannotDecodeStream(info.mime)) {
      return reopen(fileId, 'client_codec');
    }

    return targetFor(fileId, url, info);
  }

  /**
   * Open a new playback session after the current one failed: the token expired (`expired`) or
   * the stream would not decode (`media_error`). Rejects like `open`.
   */
  async function reopen(fileId: string, reason: PlaybackSessionReason): Promise<MediaStreamTarget> {
    stop();
    const url = await openPlaybackSession(fileId, reason);
    return targetFor(fileId, url, getCachedUrlInfo(fileId, 'video'));
  }

  return { open, reopen, stop };
}

export interface MediaStreamSink {
  /** A refreshed URL for the stream the player already shows. */
  refreshed: (url: string) => void;
  /** The stream to play, as one value: the player picks <audio>/<video> and <source>/hls.js from it. */
  apply: (stream: MediaStreamTarget) => void;
  transport: (state: TransportState) => void;
  /** The media cannot be shown at all: nothing to play and no session to open. */
  failed: () => void;
}

/**
 * `createMediaStream` plus what the page does with each outcome: a stream is applied, a full
 * server (`PlaybackBusyError`) is `busy` with a retry, a failed re-open is `unavailable`.
 */
export function createMediaStreamController(sink: MediaStreamSink) {
  const stream = createMediaStream(sink.refreshed);

  return {
    /**
     * Resolve the file's stream (first load, retry or reprocess). `redact` false asks for the
     * original while the reader's own redacted copy renders (see `open`).
     */
    async setup(fileId: string, keepCached = false, redact = true): Promise<void> {
      sink.transport('ready');
      try {
        sink.apply(await stream.open(fileId, keepCached, redact));
      } catch (error) {
        if (error instanceof PlaybackBusyError) {
          sink.transport('busy');
          return;
        }
        console.error('Failed to get video URL:', error);
        sink.failed();
      }
    },
    /** The player asked for a new session (an expired token, a stream that would not decode). */
    async reopen(fileId: string, reason: PlaybackSessionReason): Promise<void> {
      sink.transport('preparing');
      try {
        sink.apply(await stream.reopen(fileId, reason));
      } catch (error) {
        console.error('Failed to reopen the playback session:', error);
        sink.transport(error instanceof PlaybackBusyError ? 'busy' : 'unavailable');
      }
    },
    stop: stream.stop,
  };
}
