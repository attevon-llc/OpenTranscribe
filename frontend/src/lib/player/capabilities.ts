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

/** The two Media Source constructors: `ManagedMediaSource` is what iOS Safari 17.1+ has. */
interface MediaSourceLike {
  isTypeSupported(type: string): boolean;
}
type MediaSourceGlobals = {
  MediaSource?: MediaSourceLike;
  ManagedMediaSource?: MediaSourceLike;
};

/**
 * True when this browser cannot decode the HLS stream a session serves, whose fragmented-MP4
 * segments hls.js appends through Media Source Extensions (MDN, `MediaSource.isTypeSupported`).
 * Safari plays an HLS playlist natively without them, so without either constructor the answer
 * is `canPlayType`'s. Used for a `remuxed` session, whose picture is the original's and so may be
 * a codec this browser lacks; the server then streams a transcode instead.
 */
export function cannotDecodeStream(mime: string | null | undefined): boolean {
  if (!mime) return false;
  const scope = window as unknown as MediaSourceGlobals;
  const mediaSource = scope.MediaSource ?? scope.ManagedMediaSource;
  if (mediaSource) return !mediaSource.isTypeSupported(mime);
  return cannotPlay(mime);
}
