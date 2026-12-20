/**
 * The floating preview player: it shows what is playing (title, clock, optional subtitle), links
 * to the file at the previewed time, reports close, and re-exposes the inner player so a
 * coordinator can seek it. Opening a different clip (new file or start time) replaces the
 * inner player rather than reusing a stale one. The player library seam is faked.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$components/player/WaveformPlayer.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));
vi.mock('$lib/player/videojsHandle', async () => {
  const { createFakePlayer } = await import('$lib/player/fakePlayer');
  return {
    createVideojsHandle: (media: HTMLMediaElement) =>
      createFakePlayer(media, { variant: 'mini', audio: media.tagName === 'AUDIO' }),
  };
});

import FloatingPreviewPlayer from './FloatingPreviewPlayer.svelte';
import { fakePlayers } from '$lib/player/fakePlayer';

const props = (over: Record<string, unknown> = {}) => ({
  title: 'Interview.mp3',
  subtitle: 'Speaker One',
  currentTime: 75,
  jumpToFileId: 'file-9',
  jumpToTime: 42,
  closeTitle: 'Close preview',
  closeAriaLabel: 'Close the preview player',
  mediaUrl: 'blob:media',
  contentType: 'audio/mpeg',
  startTime: 0,
  endTime: 0,
  fileId: 'file-9',
  autoplay: false,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  fakePlayers.length = 0;
});

describe('FloatingPreviewPlayer', () => {
  it('shows the title, the clock and the subtitle', () => {
    render(FloatingPreviewPlayer, props());

    expect(screen.getByText('Interview.mp3')).toBeInTheDocument();
    expect(screen.getByText('1:15')).toBeInTheDocument();
    expect(screen.getByText('Speaker One')).toBeInTheDocument();
  });

  it('leaves out the subtitle and its separator when there is none', () => {
    render(FloatingPreviewPlayer, props({ subtitle: '' }));

    expect(document.querySelector('.preview-subtitle')).toBeNull();
    expect(document.querySelector('.preview-separator')).toBeNull();
  });

  it('links to the file at the previewed time', () => {
    render(FloatingPreviewPlayer, props());

    const link = screen.getByRole('link');
    expect(link.getAttribute('href')).toBe('/files/file-9?t=42');
  });

  it('close reports the event and carries the supplied labels', async () => {
    const close = vi.fn();
    render(FloatingPreviewPlayer, { props: props(), events: { close } } as never);

    const button = screen.getByRole('button', { name: 'Close the preview player' });
    expect(button).toHaveAttribute('title', 'Close preview');
    await fireEvent.click(button);

    expect(close).toHaveBeenCalledTimes(1);
  });

  it('uses an audio element for audio and a video element for video', () => {
    const audio = render(FloatingPreviewPlayer, props());
    expect(document.querySelector('audio')).not.toBeNull();
    expect(document.querySelector('video')).toBeNull();
    audio.unmount();

    render(FloatingPreviewPlayer, props({ contentType: 'video/mp4' }));
    expect(document.querySelector('video')).not.toBeNull();
  });

  it('seek moves the inner media element', async () => {
    const { component } = render(FloatingPreviewPlayer, props());
    const media = document.querySelector('audio') as HTMLMediaElement;

    (component as unknown as { seek: (t: number) => void }).seek(33);

    await waitFor(() => expect(media.currentTime).toBe(33));
  });

  it('getPlayer hands back the inner player handle', async () => {
    const { component } = render(FloatingPreviewPlayer, props());

    await waitFor(() => expect(fakePlayers.length).toBeGreaterThan(0));
    const handle = (component as unknown as { getPlayer: () => unknown }).getPlayer();
    expect(handle).not.toBeNull();
  });

  it('a different clip replaces the inner player instead of reusing the old one', async () => {
    const view = render(FloatingPreviewPlayer, props());
    await waitFor(() => expect(fakePlayers.length).toBe(1));

    await view.rerender(props({ fileId: 'file-10', jumpToFileId: 'file-10' }));

    await waitFor(() => expect(fakePlayers.length).toBe(2));
  });
});
