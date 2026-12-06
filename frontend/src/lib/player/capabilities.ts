/**
 * What this browser can decode, asked at load time.
 *
 * The server decides the route once per file (`services/playback/decision.py`, the measured
 * tables); this check can only DEMOTE a direct-play file to an HLS session, never promote one.
 * `canPlayType` answers `""`, `"maybe"` or `"probably"` (MDN, HTMLMediaElement.canPlayType): only
 * the empty string is a definite no, so only that demotes.
 */

/** True when the browser says it cannot play `mime` (an RFC 6381 type with a `codecs` list). */
export function cannotPlay(mime: string | null | undefined): boolean {
  if (!mime) return false;
  return document.createElement('video').canPlayType(mime) === '';
}
