/**
 * FilePlayer over the real VideoPlayer on an HLS playback session: what the user is told while
 * the session opens, is busy, cannot play, or is a conversion; and that Retry, Download the
 * original and a re-open request reach the page. `attachHls` is mocked; hls.js itself is covered
 * by `lib/player/hlsSource.test.ts`, the player-side wiring by `VideoPlayer.hls.test.ts`.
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
vi.mock('$components/WaveformPlayer.svelte', () => ({ default: () => {} }));

const hls = vi.hoisted(() => ({
  attachments: [] as Array<{ options: HlsAttachOptions; destroy: () => void }>,
}));
vi.mock('$lib/player/hlsSource', () => ({
  attachHls: (_media: HTMLMediaElement, _url: string, options: HlsAttachOptions) => {
    const attachment = { options, destroy: vi.fn() };
    hls.attachments.push(attachment);
    return attachment;
  },
}));

import FilePlayer from './FilePlayer.svelte';
import type { MediaFileDetail } from '$lib/types/media';

const FILE: MediaFileDetail = {
  uuid: 'f1',
  filename: 'a.avi',
  upload_time: '2026-01-01T00:00:00Z',
  content_type: 'video/x-msvideo',
  status: 'processing',
  transcript_segments: [],
};

const last = () => hls.attachments[hls.attachments.length - 1]!;

async function mount(events: Record<string, () => void> = {}) {
  const view = render(FilePlayer, {
    props: {
      file: FILE,
      videoUrl: '/api/files/f1/hls/tok/main.m3u8',
      delivery: 'hls',
      playbackMode: 'transcoded',
      transport: 'preparing',
      schedule: vi.fn(),
    },
    events,
  } as never);
  await tick();
  await tick();
  return view;
}

const status = (container: HTMLElement) =>
  container.querySelector('[data-status]')?.getAttribute('data-status');

beforeEach(() => {
  hls.attachments.length = 0;
});

describe('FilePlayer on an HLS session', () => {
  it('says it is preparing until the first canplay, then notes the transcode', async () => {
    const { container, getByText, queryByText } = await mount();
    expect(status(container)).toBe('preparing');
    expect(getByText('videoPlayer.preparingPlayback')).toBeTruthy();

    await fireEvent(container.querySelector('video#player')!, new Event('canplay'));

    expect(queryByText('videoPlayer.preparingPlayback')).toBeNull();
    expect(status(container)).toBe('transcoded');
    expect(getByText('videoPlayer.transcodedNotice')).toBeTruthy();
  });

  it('shows busy with a retry that reaches the page, and does not re-open', async () => {
    const retry = vi.fn();
    const reopen = vi.fn();
    const { container, getByRole, findByText } = await mount({ retry, reopen });

    last().options.onFatal('busy');
    await findByText('videoPlayer.playbackBusy');
    expect(status(container)).toBe('busy');
    await fireEvent.click(getByRole('button', { name: 'common.retry' }));

    expect(retry).toHaveBeenCalledTimes(1);
    expect(reopen).not.toHaveBeenCalled();
  });

  it('shows unavailable when the browser cannot play HLS, and download goes to the page', async () => {
    const download = vi.fn();
    const { container, getByRole, findByText } = await mount({ download });

    last().options.onFatal('unsupported');
    await findByText('videoPlayer.playbackUnavailable');
    expect(status(container)).toBe('unavailable');
    await fireEvent.click(getByRole('button', { name: 'videoPlayer.downloadOriginal' }));

    expect(download).toHaveBeenCalledTimes(1);
    expect((download.mock.calls[0] as unknown as [CustomEvent])[0].detail).toEqual({
      mode: 'video_original',
    });
  });

  it('passes the re-open request on, and gives up as unavailable after one that did not play', async () => {
    const reopen = vi.fn();
    const { container, findByText } = await mount({ reopen });

    last().options.onFatal('network');
    expect(reopen).toHaveBeenCalledTimes(1);
    expect((reopen.mock.calls[0] as unknown as [CustomEvent])[0].detail).toEqual({
      reason: 'expired',
    });
    last().options.onFatal('media');

    await findByText('videoPlayer.playbackUnavailable');
    expect(status(container)).toBe('unavailable');
    expect(reopen).toHaveBeenCalledTimes(1);
  });
});
