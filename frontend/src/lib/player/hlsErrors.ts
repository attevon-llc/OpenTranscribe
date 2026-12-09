/**
 * What a fatal HLS error means for the player. Kept apart from `hlsSource` so the mapping has no
 * hls.js import and is unit-tested without the library.
 */

const SERVICE_UNAVAILABLE = 503;
/** What the server answers for an expired or revoked session token (the uniform not-found). */
const SESSION_NOT_FOUND = 404;

/**
 * Why an attachment gave up. `busy`: the server has no free playback slot (503, `playback_busy`).
 * `network`: an expired or revoked token (404) or exhausted retries. `media`: a decode or buffer
 * failure hls.js could not recover. `unsupported`: this browser cannot play HLS at all.
 */
export type HlsFatalKind = 'busy' | 'network' | 'media' | 'unsupported';

/** The fields of an hls.js `ErrorData` the classification reads. */
interface ErrorSummary {
  type: string;
  response?: { code?: number };
}

/** What a fatal hls.js error means for the player. Pure, so the mapping is table-tested. */
export function classifyFatal(data: ErrorSummary): HlsFatalKind {
  if (data.type === 'networkError') {
    return data.response?.code === SERVICE_UNAVAILABLE ? 'busy' : 'network';
  }
  return data.type === 'mediaError' ? 'media' : 'unsupported';
}

/**
 * Whether an error, fatal or not, means the session itself is gone: its URL answered 404. hls.js
 * does not retry a 4xx where it can switch variant, but a session has one variant, and with no
 * alternate its stream controller retries the fragment anyway (`noAlternate` in
 * `base-stream-controller.ts`, v1.7.4) through `fragLoadPolicy`'s six back-off retries, about
 * 31 s, before the error turns fatal. No retry brings a token back, so the player opens a new
 * session at once instead of sitting through that.
 */
export function sessionGone(data: ErrorSummary): boolean {
  return data.type === 'networkError' && data.response?.code === SESSION_NOT_FOUND;
}
