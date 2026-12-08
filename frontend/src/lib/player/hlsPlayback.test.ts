/**
 * The HLS lifecycle of one player: attach at a position, re-attach on a new URL or element,
 * and what a fatal failure does (busy, reopen once, unavailable). `attachHls` is mocked.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import type { HlsAttachOptions } from './hlsSource';

const released = vi.hoisted(() => ({ urls: [] as string[] }));
vi.mock('$lib/player/hlsRelease', () => ({
  releaseHlsSession: (url: string) => released.urls.push(url),
}));

const hls = vi.hoisted(() => ({
  attachments: [] as Array<{ url: string; options: HlsAttachOptions; destroy: () => void }>,
}));
vi.mock('$lib/player/hlsSource', () => ({
  attachHls: (_media: HTMLMediaElement, url: string, options: HlsAttachOptions) => {
    const attachment = { url, options, destroy: vi.fn() };
    hls.attachments.push(attachment);
    return attachment;
  },
}));

import { createHlsPlayback } from './hlsPlayback';

const media = () => document.createElement('video');
const last = () => hls.attachments[hls.attachments.length - 1]!;

const made: Array<ReturnType<typeof createHlsPlayback>> = [];

function setup() {
  const setTransport = vi.fn();
  const reopen = vi.fn();
  const playback = createHlsPlayback({ setTransport, reopen });
  made.push(playback);
  return { playback, setTransport, reopen };
}

// A playback left attached keeps its `pagehide` listener on `window`.
afterEach(() => {
  for (const playback of made.splice(0)) playback.stop();
});

beforeEach(() => {
  hls.attachments.length = 0;
  released.urls.length = 0;
});

describe('createHlsPlayback', () => {
  it('attaches at the start position and reports preparing', () => {
    const { playback, setTransport } = setup();
    playback.attach(media(), 'u1', 42);
    expect(last().url).toBe('u1');
    expect(last().options.startPosition).toBe(42);
    expect(setTransport).toHaveBeenCalledWith('preparing');
  });

  it('knows which url on which element is already playing', () => {
    const { playback } = setup();
    const m = media();
    expect(playback.isAttachedTo(m, 'u1')).toBe(false);
    playback.attach(m, 'u1', 0);
    expect(playback.isAttachedTo(m, 'u1')).toBe(true);
    expect(playback.isAttachedTo(m, 'u2')).toBe(false);
    expect(playback.isAttachedTo(media(), 'u1')).toBe(false);
  });

  it('destroys the previous attachment when attaching again, and on stop', () => {
    const { playback } = setup();
    const m = media();
    playback.attach(m, 'u1', 0);
    const first = last();
    playback.attach(m, 'u2', 10);
    expect(first.destroy).toHaveBeenCalledTimes(1);
    playback.stop();
    expect(last().destroy).toHaveBeenCalledTimes(1);
    expect(playback.isAttachedTo(m, 'u2')).toBe(false);
  });

  it('shows busy for a full server and does not reopen', () => {
    const { playback, setTransport, reopen } = setup();
    playback.attach(media(), 'u1', 0);
    last().options.onFatal('busy');
    expect(setTransport).toHaveBeenLastCalledWith('busy');
    expect(reopen).not.toHaveBeenCalled();
  });

  it('reopens once with the matching reason, then gives up as unavailable', () => {
    const { playback, setTransport, reopen } = setup();
    playback.attach(media(), 'u1', 0);
    last().options.onFatal('network');
    expect(reopen).toHaveBeenCalledWith('expired');

    playback.attach(media(), 'u2', 0);
    last().options.onFatal('media');
    expect(reopen).toHaveBeenCalledTimes(1);
    expect(setTransport).toHaveBeenLastCalledWith('unavailable');
  });

  it('allows a new reopen after playback has progressed', () => {
    const { playback, reopen } = setup();
    playback.attach(media(), 'u1', 0);
    last().options.onFatal('media');
    playback.progressed();
    playback.attach(media(), 'u2', 0);
    last().options.onFatal('network');
    expect(reopen.mock.calls).toEqual([['media_error'], ['expired']]);
  });

  it('is unavailable when the browser cannot play HLS', () => {
    const { playback, setTransport, reopen } = setup();
    playback.attach(media(), 'u1', 0);
    last().options.onFatal('unsupported');
    expect(setTransport).toHaveBeenLastCalledWith('unavailable');
    expect(reopen).not.toHaveBeenCalled();
  });

  describe('giving the session back', () => {
    it('releases the session when the player stops, once', () => {
      const { playback } = setup();
      playback.attach(media(), 'u1', 0);
      playback.stop();
      playback.stop();
      expect(released.urls).toEqual(['u1']);
    });

    it('releases the old session when a different URL replaces it, not when the same URL moves element', () => {
      const { playback } = setup();
      playback.attach(media(), 'u1', 0);
      playback.attach(media(), 'u1', 0);
      expect(released.urls).toEqual([]);
      playback.attach(media(), 'u2', 0);
      expect(released.urls).toEqual(['u1']);
    });

    it('releases when the page is hidden for good, and keeps the session for a page that comes back', () => {
      const { playback } = setup();
      playback.attach(media(), 'u1', 0);
      window.dispatchEvent(new Event('pagehide'));
      expect(released.urls).toEqual(['u1']);
      playback.stop();
      expect(released.urls).toEqual(['u1', 'u1']);
    });

    it('stops listening for the page leaving once the player has stopped', () => {
      const { playback } = setup();
      playback.attach(media(), 'u1', 0);
      playback.stop();
      released.urls.length = 0;
      window.dispatchEvent(new Event('pagehide'));
      expect(released.urls).toEqual([]);
    });

    it('releases nothing when nothing was attached', () => {
      const { playback } = setup();
      playback.stop();
      expect(released.urls).toEqual([]);
    });
  });
});
