/**
 * The per-frame clock: frames only while playing and visible, the frame's own media time for
 * video, one tick on pause or a paused seek, and a clean teardown.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPlaybackTicker } from './playbackTicker';

class FakeMedia extends EventTarget {
  paused = true;
  ended = false;
  currentTime = 0;
}

class FakeVideo extends FakeMedia {
  callbacks = new Map<number, (now: number, meta: { mediaTime: number }) => void>();
  private next = 1;
  requestVideoFrameCallback(cb: (now: number, meta: { mediaTime: number }) => void) {
    const id = this.next++;
    this.callbacks.set(id, cb);
    return id;
  }
  cancelVideoFrameCallback(id: number) {
    this.callbacks.delete(id);
  }
  frame(mediaTime: number) {
    const [id, cb] = [...this.callbacks][0] ?? [];
    if (id === undefined || !cb) throw new Error('no frame callback pending');
    this.callbacks.delete(id);
    cb(0, { mediaTime });
  }
}

const asMedia = (m: FakeMedia) => m as unknown as HTMLMediaElement;
const setVisibility = (state: 'visible' | 'hidden') => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, value: state });
  document.dispatchEvent(new Event('visibilitychange'));
};

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame'] });
  setVisibility('visible');
});

afterEach(() => {
  vi.useRealTimers();
});

describe('createPlaybackTicker (video)', () => {
  it('ticks with each frame media time while playing, not while paused', () => {
    const media = new FakeVideo();
    const seen: number[] = [];
    createPlaybackTicker(asMedia(media), (t) => seen.push(t));
    expect(media.callbacks.size).toBe(0);

    media.paused = false;
    media.dispatchEvent(new Event('playing'));
    media.frame(1.25);
    media.frame(1.29);
    expect(seen).toEqual([1.25, 1.29]);
  });

  it('emits one final tick on pause and schedules no more frames', () => {
    const media = new FakeVideo();
    const seen: number[] = [];
    createPlaybackTicker(asMedia(media), (t) => seen.push(t));
    media.paused = false;
    media.dispatchEvent(new Event('playing'));
    media.currentTime = 3;
    media.paused = true;
    media.dispatchEvent(new Event('pause'));
    expect(seen).toEqual([3]);
    expect(media.callbacks.size).toBe(0);
  });

  it('ticks once for a seek while paused', () => {
    const media = new FakeVideo();
    const seen: number[] = [];
    createPlaybackTicker(asMedia(media), (t) => seen.push(t));
    media.currentTime = 42;
    media.dispatchEvent(new Event('seeked'));
    expect(seen).toEqual([42]);
  });

  it('stops while the tab is hidden and resumes when it is visible again', () => {
    const media = new FakeVideo();
    createPlaybackTicker(asMedia(media), () => {});
    media.paused = false;
    media.dispatchEvent(new Event('playing'));
    expect(media.callbacks.size).toBe(1);
    setVisibility('hidden');
    expect(media.callbacks.size).toBe(0);
    setVisibility('visible');
    expect(media.callbacks.size).toBe(1);
  });

  it('removes its listeners and pending frame on destroy', () => {
    const media = new FakeVideo();
    const seen: number[] = [];
    const ticker = createPlaybackTicker(asMedia(media), (t) => seen.push(t));
    media.paused = false;
    media.dispatchEvent(new Event('playing'));
    ticker.destroy();
    expect(media.callbacks.size).toBe(0);
    media.dispatchEvent(new Event('seeked'));
    expect(seen).toEqual([]);
  });
});

describe('createPlaybackTicker (audio)', () => {
  it('reads currentTime on each animation frame while playing', () => {
    const media = new FakeMedia();
    const seen: number[] = [];
    createPlaybackTicker(asMedia(media), (t) => seen.push(t));
    media.paused = false;
    media.currentTime = 2;
    media.dispatchEvent(new Event('playing'));
    vi.advanceTimersToNextFrame();
    media.currentTime = 2.02;
    vi.advanceTimersToNextFrame();
    expect(seen).toEqual([2, 2.02]);
  });
});
