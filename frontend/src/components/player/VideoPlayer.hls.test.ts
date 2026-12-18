/**
 * VideoPlayer on an HLS playback session: hls.js is attached to the page's own `<video>` (no
 * `<source>`), a fatal failure asks the page to re-open the session, and a direct original that
 * will not decode asks for one too. What the user sees of the transport states is drawn by
 * `FilePlayer`'s overlay and covered in `fileDetail/FilePlayer.hls.test.ts`. `attachHls` is mocked; the
 * library behind it is covered by `lib/player/hlsSource.test.ts`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import { tick } from 'svelte';
import type { HlsAttachment } from '$testMocks/playerMocks';

vi.mock('$lib/player/videojsPlayer', async () =>
  (await import('$testMocks/playerMocks')).fakeVideojsPlayerModule()
);
vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

const hls = vi.hoisted(() => ({ attachments: [] as HlsAttachment[] }));
vi.mock('$lib/player/hlsSource', async () =>
  (await import('$testMocks/playerMocks')).recordingHlsSourceModule(hls.attachments)
);

const released = vi.hoisted(() => ({ urls: [] as string[] }));
vi.mock('$lib/player/hlsRelease', async () =>
  (await import('$testMocks/playerMocks')).recordingHlsReleaseModule(released.urls)
);

import VideoPlayer from './VideoPlayer.svelte';

const last = () => hls.attachments[hls.attachments.length - 1]!;

async function mount(props: Record<string, unknown>, events: Record<string, () => void> = {}) {
  const view = render(VideoPlayer, {
    props: {
      videoUrl: '/api/files/f1/hls/tok/main.m3u8',
      delivery: 'hls',
      playbackMode: 'transcoded',
      file: { uuid: 'f1', content_type: 'video/x-msvideo' },
      ...props,
    },
    events,
  } as never);
  await tick();
  await tick();
  return view;
}

beforeEach(() => {
  hls.attachments.length = 0;
  released.urls.length = 0;
});

describe('HLS delivery', () => {
  it('attaches hls.js to the video with no <source>', async () => {
    const { container } = await mount({});

    const video = container.querySelector('video#player') as HTMLVideoElement;
    expect(video.querySelector('source')).toBeNull();
    expect(hls.attachments).toHaveLength(1);
    expect(last().media).toBe(video);
    expect(last().url).toBe('/api/files/f1/hls/tok/main.m3u8');
    expect(last().options.startPosition).toBe(0);
  });

  it('plays an audio-only session in an <audio> element', async () => {
    const { container } = await mount({
      playbackMode: 'audio_only',
      file: { uuid: 'f1', content_type: 'video/x-msvideo' },
    });
    expect(container.querySelector('audio#player')).not.toBeNull();
    expect(last().media).toBe(container.querySelector('audio#player'));
  });

  it('plays a converted audio original in an <audio> element, whatever type the playlist reports', async () => {
    const { container } = await mount({
      playbackMode: 'converted',
      streamContentType: 'application/vnd.apple.mpegurl',
      file: { uuid: 'f1', content_type: 'audio/x-aiff' },
    });
    expect(container.querySelector('audio#player')).not.toBeNull();
    expect(container.querySelector('video')).toBeNull();
    expect(last().media).toBe(container.querySelector('audio#player'));
  });

  it('re-attaches at the playhead when the session URL is replaced (token refresh)', async () => {
    const { container, rerender } = await mount({});
    const video = container.querySelector('video#player') as HTMLVideoElement;
    Object.defineProperty(video, 'currentTime', { value: 75, writable: true });
    const first = last();

    await rerender({ videoUrl: '/api/files/f1/hls/tok2/main.m3u8' });
    await tick();

    expect(first.destroy).toHaveBeenCalledTimes(1);
    expect(last().url).toBe('/api/files/f1/hls/tok2/main.m3u8');
    expect(last().options.startPosition).toBe(75);
  });

  it('asks the page to re-open the session when the token has expired', async () => {
    const reopen = vi.fn();
    await mount({}, { reopen });

    last().options.onFatal('network');

    expect(reopen).toHaveBeenCalledTimes(1);
    expect((reopen.mock.calls[0] as unknown as [CustomEvent])[0].detail).toEqual({
      reason: 'expired',
    });
  });

  it('gives up after one re-open that did not get playing', async () => {
    const reopen = vi.fn();
    await mount({}, { reopen });

    last().options.onFatal('media');
    last().options.onFatal('network');

    expect(reopen).toHaveBeenCalledTimes(1);
  });

  it('releases hls.js and the engine session when the player goes away', async () => {
    const { unmount } = await mount({});
    const attached = last();
    expect(released.urls).toEqual([]);
    unmount();
    expect(attached.destroy).toHaveBeenCalledTimes(1);
    expect(released.urls).toEqual(['/api/files/f1/hls/tok/main.m3u8']);
  });
});

describe('direct play that will not decode', () => {
  it('asks for a session with media_error, once', async () => {
    const reopen = vi.fn();
    const { container } = await mount(
      {
        delivery: 'progressive',
        playbackMode: 'original',
        videoUrl: 'https://s3/orig.mp4',
        file: { uuid: 'f1', content_type: 'video/mp4' },
      },
      { reopen }
    );
    const video = container.querySelector('video#player') as HTMLVideoElement;
    Object.defineProperty(video, 'error', { value: { code: 4 }, configurable: true });

    await fireEvent(video, new Event('error'));
    await fireEvent(video, new Event('error'));

    expect(reopen).toHaveBeenCalledTimes(1);
    expect((reopen.mock.calls[0] as unknown as [CustomEvent])[0].detail).toEqual({
      reason: 'media_error',
    });
    expect(hls.attachments).toHaveLength(0);
  });
});
