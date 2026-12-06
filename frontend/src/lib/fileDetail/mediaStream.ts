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
  openPlaybackSession,
  type PlaybackDelivery,
  type PlaybackMode,
  type PlaybackSessionReason,
  type CachedUrlInfo,
} from '$lib/api/mediaUrl';
import { cannotPlay } from '$lib/player/capabilities';

export interface MediaStreamTarget {
  url: string;
  /**
   * What the URL serves, which can differ from the upload: a converted copy of audio no
   * browser decodes, or only the audio track of a video no browser shows. The player picks
   * `<audio>` vs `<video>` from it, so the page sets it before the URL.
   */
  contentType: string;
  playbackMode: PlaybackMode | null;
  /** `hls`: `url` is a playlist the player attaches hls.js to, with no `<source>`. */
  delivery: PlaybackDelivery;
}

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
    } satisfies MediaStreamTarget;
  }

  /**
   * Resolve the stream URL for `fileId` and (re)start its refresher. Rejects when the media
   * is unavailable (or `PlaybackBusyError` when a needed HLS session has no free slot); the
   * previous refresher is stopped either way.
   *
   * @param keepCached First load only. The only cached entry can then be the gallery's hover
   *   prefetch (seconds old, and `getMediaStreamUrl` already refuses one near expiry);
   *   clearing it made a second identical request.
   */
  async function open(fileId: string, keepCached = false): Promise<MediaStreamTarget> {
    stop();
    if (!keepCached) clearMediaUrlCache(fileId);

    const url = await getMediaStreamUrl(fileId, 'video');
    const info = getCachedUrlInfo(fileId, 'video');
    const directPlay = info?.delivery === 'progressive' && info.playback === 'original';
    if (directPlay && cannotPlay(info.mime)) {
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
