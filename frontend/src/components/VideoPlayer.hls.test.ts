/**
 * VideoPlayer on an HLS playback session: hls.js is attached to the page's own `<video>` (no
 * `<source>`), the transport states show, a fatal failure asks the page to re-open the session,
 * and a direct original that will not decode asks for one too. `attachHls` is mocked; the
 * library behind it is covered by `lib/player/hlsSource.test.ts`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import { tick } from 'svelte';
import type { HlsAttachOptions } from '$lib/player/hlsSource';

vi.mock('$lib/player/videojsPlayer', async () => {
  const { createFakePlayer } = await import('$lib/player/fakePlayer');
  return {
    createVideojsPlayer: (media: HTMLMediaElement) =>
      createFakePlayer(media, { variant: 'full', audio: media.tagName === 'AUDIO' }),
  };
});
vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

const hls = vi.hoisted(() => ({
  attachments: [] as Array<{
    media: HTMLMediaElement;
    url: string;
    options: HlsAttachOptions;
    destroy: ReturnType<typeof import('vitest').vi.fn>;
  }>,
}));
vi.mock('$lib/player/hlsSource', () => ({
  attachHls: (media: HTMLMediaElement, url: string, options: HlsAttachOptions) => {
    const attachment = { media, url, options, destroy: vi.fn() };
    hls.attachments.push(attachment);
    return attachment;
  },
}));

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
});

describe('HLS delivery', () => {
  it('attaches hls.js to the video with no <source> and says it is preparing', async () => {
    const { container, getAllByRole } = await mount({});

    const video = container.querySelector('video#player') as HTMLVideoElement;
    expect(video.querySelector('source')).toBeNull();
    expect(hls.attachments).toHaveLength(1);
    expect(last().media).toBe(video);
    expect(last().url).toBe('/api/files/f1/hls/tok/main.m3u8');
    expect(last().options.startPosition).toBe(0);
    expect(
      getAllByRole('status').some((el) => el.textContent?.includes('videoPlayer.preparingPlayback'))
    ).toBe(true);
  });

  it('clears preparing at the first canplay and then notes the transcode', async () => {
    const { container, queryByText, getByText } = await mount({});

    await fireEvent(container.querySelector('video#player')!, new Event('canplay'));

    expect(queryByText('videoPlayer.preparingPlayback')).toBeNull();
    expect(getByText('videoPlayer.transcodedNotice')).toBeTruthy();
  });

  it('plays an audio-only session in an <audio> element', async () => {
    const { container } = await mount({
      playbackMode: 'audio_only',
      file: { uuid: 'f1', content_type: 'video/x-msvideo' },
    });
    expect(container.querySelector('audio#player')).not.toBeNull();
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

  it('shows busy with a retry, and does not re-open', async () => {
    const reopen = vi.fn();
    const retry = vi.fn();
    const { findByRole, getByRole } = await mount({}, { reopen, retry });

    last().options.onFatal('busy');
    const alert = await findByRole('alert');
    expect(alert.textContent).toContain('videoPlayer.playbackBusy');
    await fireEvent.click(getByRole('button', { name: 'common.retry' }));

    expect(retry).toHaveBeenCalledTimes(1);
    expect(reopen).not.toHaveBeenCalled();
  });

  it('shows unavailable when the browser cannot play HLS, and download goes to the page', async () => {
    const download = vi.fn();
    const { findByRole, getByRole } = await mount({}, { download });

    last().options.onFatal('unsupported');
    expect((await findByRole('alert')).textContent).toContain('videoPlayer.playbackUnavailable');
    await fireEvent.click(getByRole('button', { name: 'videoPlayer.downloadOriginal' }));

    expect(download).toHaveBeenCalledTimes(1);
    expect((download.mock.calls[0] as unknown as [CustomEvent])[0].detail).toEqual({
      mode: 'video_original',
    });
  });

  it('gives up after one re-open that did not get playing', async () => {
    const reopen = vi.fn();
    const { findByRole } = await mount({}, { reopen });

    last().options.onFatal('media');
    last().options.onFatal('network');

    expect(reopen).toHaveBeenCalledTimes(1);
    expect((await findByRole('alert')).textContent).toContain('videoPlayer.playbackUnavailable');
  });

  it('releases hls.js when the player goes away', async () => {
    const { unmount } = await mount({});
    const attached = last();
    unmount();
    expect(attached.destroy).toHaveBeenCalledTimes(1);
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
