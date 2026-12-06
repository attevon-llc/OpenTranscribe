/**
 * What a fatal HLS error means for the player. Kept apart from `hlsSource` so the mapping has no
 * hls.js import and is unit-tested without the library.
 */

const SERVICE_UNAVAILABLE = 503;

/**
 * Why an attachment gave up. `busy`: the server has no free playback slot (503, `playback_busy`).
 * `network`: an expired or revoked token (404) or exhausted retries. `media`: a decode or buffer
 * failure hls.js could not recover. `unsupported`: this browser cannot play HLS at all.
 */
export type HlsFatalKind = 'busy' | 'network' | 'media' | 'unsupported';

/** The fields of an hls.js `ErrorData` the classification reads. */
interface FatalSummary {
  type: string;
  response?: { code?: number };
}

/** What a fatal hls.js error means for the player. Pure, so the mapping is table-tested. */
export function classifyFatal(data: FatalSummary): HlsFatalKind {
  if (data.type === 'networkError') {
    return data.response?.code === SERVICE_UNAVAILABLE ? 'busy' : 'network';
  }
  return data.type === 'mediaError' ? 'media' : 'unsupported';
}
