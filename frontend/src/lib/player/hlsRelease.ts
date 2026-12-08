/**
 * Hand an HLS playback session back to the server when the viewer leaves it.
 *
 * The engine holds a session's transcode slot until `playback.session_idle_s` after the last
 * request, and it has only a few (`playback.max_sessions`), so a viewer who navigates away would
 * keep a slot for a minute. The page sends `POST <session>/release` the moment it stops playing
 * the session (the player is destroyed, the URL is replaced, the page is unloading).
 *
 * The request must outlive the page and must never delay it, which is what
 * `navigator.sendBeacon()` is for: it queues a small POST that the browser delivers
 * asynchronously, even while the document unloads (MDN, "Navigator: sendBeacon() method",
 * https://developer.mozilla.org/en-US/docs/Web/API/Navigator/sendBeacon). It returns `false`
 * when the browser would not queue it; `fetch(..., { keepalive: true })` is the documented
 * equivalent (MDN, "Window: fetch() method, keepalive",
 * https://developer.mozilla.org/en-US/docs/Web/API/Window/fetch#keepalive). The route needs no
 * `Authorization` header (the signed token in the path is the credential), and the beacon sends no
 * body, so it is a CORS-simple request with no preflight.
 *
 * Nothing here throws or waits: a release that fails leaves the engine's idle timeout to do it.
 */

const PLAYLIST_NAME = '/main.m3u8';
const RELEASE_NAME = '/release';

/** The release URL of the session whose playlist is `playlistUrl`, or null when it is not one. */
export function releaseUrlOf(playlistUrl: string): string | null {
  const queryAt = playlistUrl.search(/[?#]/);
  const path = queryAt === -1 ? playlistUrl : playlistUrl.slice(0, queryAt);
  if (!path.endsWith(PLAYLIST_NAME)) return null;
  return path.slice(0, -PLAYLIST_NAME.length) + RELEASE_NAME;
}

/** Release the session behind `playlistUrl`, fire and forget. */
export function releaseHlsSession(playlistUrl: string): void {
  const url = releaseUrlOf(playlistUrl);
  if (url === null) return;
  try {
    if (typeof navigator !== 'undefined' && navigator.sendBeacon?.(url)) return;
    void fetch(url, { method: 'POST', keepalive: true, credentials: 'include' }).catch(() => {});
  } catch {
    // A release is a courtesy to the next viewer; the idle timeout covers a lost one.
  }
}
