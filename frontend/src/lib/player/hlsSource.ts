/**
 * HLS playback on the page's own `<video>`/`<audio>`, behind the `PlayerHandle` seam (#1327).
 *
 * The only importer of hls.js (pinned `1.7.4`; API: github.com/video-dev/hls.js/blob/v1.7.4/docs/API.md).
 * hls.js is attached to the element the host already renders, so Video.js and the seam stay as
 * they are. The library loads on first use as its own chunk: only a view that plays an HLS
 * playback session (`media/playback-session`) pays for it. It is the `light` build (hls.js README,
 * "Build tasks"): the engine's playlists are one muxed fMP4 rendition, with no alternate audio, subtitle
 * tracks, DRM or interstitials, so the features the light build leaves out are never asked for.
 *
 * Which engine plays: `Hls.isSupported()` (Media Source Extensions, or ManagedMediaSource on iOS
 * 17.1+) uses hls.js; a browser without MSE that plays the playlist itself (iPhone Safari before
 * 17.1) gets `media.src = url`; anything else reports `unsupported`.
 */
import { classifyFatal, sessionGone, type HlsFatalKind } from '$lib/player/hlsErrors';

export interface HlsAttachOptions {
  /** Seconds into the media to start at (a re-attach resumes here). */
  startPosition?: number;
  /** Called at most once per attachment, after which it plays nothing more. */
  onFatal: (kind: HlsFatalKind) => void;
}

export interface HlsAttachment {
  /** Stop loading and release the element. Safe before the library has loaded, and idempotent. */
  destroy: () => void;
}

const NATIVE_HLS_TYPE = 'application/vnd.apple.mpegurl';
/** `MediaError.MEDIA_ERR_NETWORK`. */
const MEDIA_ERR_NETWORK = 2;

function attachWithHlsJs(
  Hls: typeof import('hls.js').default,
  media: HTMLMediaElement,
  url: string,
  { startPosition = 0, onFatal }: HlsAttachOptions
): () => void {
  // maxBufferLength is hls.js's own default; the server throttles at 10 segments (60 s) ahead,
  // above it, so the player never stalls the throttle.
  const hls = new Hls({ startPosition, maxBufferLength: 30, backBufferLength: 60 });
  let recovered = false;
  let finished = false;

  hls.on(Hls.Events.ERROR, (_event, data) => {
    if (finished) return;
    if (!data.fatal) {
      if (!sessionGone(data)) return;
      // Stop hls.js retrying a URL that will never answer again.
      hls.stopLoad();
    } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR && !recovered) {
      recovered = true;
      hls.recoverMediaError();
      return;
    }
    finished = true;
    onFatal(classifyFatal(data));
  });
  hls.loadSource(url);
  hls.attachMedia(media);

  return () => {
    finished = true;
    hls.destroy();
  };
}

function attachNative(
  media: HTMLMediaElement,
  url: string,
  { startPosition = 0, onFatal }: HlsAttachOptions
): () => void {
  let finished = false;
  const onMetadata = () => {
    if (startPosition > 0) media.currentTime = startPosition;
  };
  const onError = () => {
    if (finished) return;
    finished = true;
    onFatal(media.error?.code === MEDIA_ERR_NETWORK ? 'network' : 'media');
  };
  media.addEventListener('loadedmetadata', onMetadata, { once: true });
  media.addEventListener('error', onError);
  media.src = url;

  return () => {
    finished = true;
    media.removeEventListener('loadedmetadata', onMetadata);
    media.removeEventListener('error', onError);
    media.removeAttribute('src');
    media.load();
  };
}

/** Play the HLS playlist at `url` on `media`. The returned handle ends it. */
export function attachHls(
  media: HTMLMediaElement,
  url: string,
  options: HlsAttachOptions
): HlsAttachment {
  let destroyed = false;
  let release: (() => void) | null = null;

  void (async () => {
    let Hls: typeof import('hls.js').default;
    try {
      Hls = (await import('hls.js/light')).default;
    } catch (error) {
      console.error('The HLS player library failed to load:', error);
      if (!destroyed) options.onFatal('unsupported');
      return;
    }
    if (destroyed) return;

    if (Hls.isSupported()) {
      release = attachWithHlsJs(Hls, media, url, options);
    } else if (media.canPlayType(NATIVE_HLS_TYPE)) {
      release = attachNative(media, url, options);
    } else {
      options.onFatal('unsupported');
    }
  })();

  return {
    destroy() {
      destroyed = true;
      release?.();
      release = null;
    },
  };
}
