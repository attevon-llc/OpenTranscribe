/**
 * A per-frame clock for the media element, for the active-word highlight (plan F-a): video is
 * ticked by `requestVideoFrameCallback` (one call per presented frame, with the frame's own media
 * time), audio by `requestAnimationFrame`. It runs only while the media is playing and the tab is
 * visible; a paused seek or a pause emits one final tick, so the highlight lands where the
 * playhead is. `timeupdate` (about 4 Hz) is never the clock: a word can be 200 ms long.
 *
 * MDN: HTMLVideoElement.requestVideoFrameCallback (Baseline 2024), Window.requestAnimationFrame
 * (paused in background tabs, which is the behaviour wanted here).
 */

export interface PlaybackTicker {
  destroy(): void;
}

type VideoWithFrames = HTMLVideoElement & {
  requestVideoFrameCallback?: (
    callback: (now: number, meta: { mediaTime: number }) => void
  ) => number;
  cancelVideoFrameCallback?: (handle: number) => void;
};

export function createPlaybackTicker(
  media: HTMLMediaElement,
  onTime: (seconds: number) => void
): PlaybackTicker {
  const video = media as VideoWithFrames;
  const frames = typeof video.requestVideoFrameCallback === 'function';
  let handle: number | null = null;

  const running = () => !media.paused && !media.ended && document.visibilityState === 'visible';

  function schedule() {
    if (handle !== null || !running()) return;
    if (frames && video.requestVideoFrameCallback) {
      handle = video.requestVideoFrameCallback((_now, meta) => {
        handle = null;
        onTime(meta.mediaTime);
        schedule();
      });
    } else {
      handle = requestAnimationFrame(() => {
        handle = null;
        onTime(media.currentTime);
        schedule();
      });
    }
  }

  function cancel() {
    if (handle === null) return;
    if (frames && video.cancelVideoFrameCallback) video.cancelVideoFrameCallback(handle);
    else cancelAnimationFrame(handle);
    handle = null;
  }

  const once = () => onTime(media.currentTime);
  const start = () => schedule();
  const stop = () => {
    cancel();
    once();
  };
  const onVisibility = () => (document.visibilityState === 'visible' ? start() : cancel());

  media.addEventListener('playing', start);
  media.addEventListener('pause', stop);
  media.addEventListener('ended', stop);
  media.addEventListener('seeked', once);
  document.addEventListener('visibilitychange', onVisibility);
  start();

  return {
    destroy() {
      cancel();
      media.removeEventListener('playing', start);
      media.removeEventListener('pause', stop);
      media.removeEventListener('ended', stop);
      media.removeEventListener('seeked', once);
      document.removeEventListener('visibilitychange', onVisibility);
    },
  };
}
