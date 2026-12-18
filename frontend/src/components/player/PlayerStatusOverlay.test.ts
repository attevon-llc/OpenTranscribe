import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => {
  const { readable } = await import('svelte/store');
  return { t: readable((key: string) => key), locale: readable('en') };
});

import PlayerStatusOverlay from './PlayerStatusOverlay.svelte';

afterEach(() => vi.useRealTimers());

describe('PlayerStatusOverlay', () => {
  it('renders nothing without a status', () => {
    const { container } = render(PlayerStatusOverlay, { props: { status: null } });
    expect(container.querySelector('[role="status"]')).toBeNull();
  });

  it.each([
    ['preparing', 'videoPlayer.preparingPlayback'],
    ['busy', 'videoPlayer.playbackBusy'],
    ['unavailable', 'videoPlayer.playbackUnavailable'],
    ['audioOnly', 'videoPlayer.audioOnlyPreview'],
    ['transcoded', 'videoPlayer.transcodedNotice'],
  ] as const)('shows the copy for %s in a polite status region', (status, key) => {
    const { container } = render(PlayerStatusOverlay, { props: { status } });
    const region = container.querySelector('[role="status"]');
    expect(region?.textContent).toContain(key);
  });

  it('adds the long hint to "preparing" only after the delay', async () => {
    vi.useFakeTimers();
    const { container } = render(PlayerStatusOverlay, { props: { status: 'preparing' } });
    expect(container.textContent).not.toContain('videoPlayer.preparingPlaybackLong');
    await vi.advanceTimersByTimeAsync(5000);
    expect(container.textContent).toContain('videoPlayer.preparingPlaybackLong');
  });

  it('resets the long hint when preparing ends and starts again', async () => {
    vi.useFakeTimers();
    const { container, rerender } = render(PlayerStatusOverlay, {
      props: { status: 'preparing' },
    });
    await vi.advanceTimersByTimeAsync(5000);
    await rerender({ status: null });
    await rerender({ status: 'preparing' });
    expect(container.textContent).not.toContain('videoPlayer.preparingPlaybackLong');
  });

  it('offers a retry for busy and the original download for unavailable', async () => {
    const onRetry = vi.fn();
    const busy = render(PlayerStatusOverlay, {
      props: { status: 'busy' },
      events: { retry: onRetry },
    });
    await fireEvent.click(busy.getByRole('button'));
    expect(onRetry).toHaveBeenCalledTimes(1);
    busy.unmount();

    const onDownload = vi.fn();
    const gone = render(PlayerStatusOverlay, {
      props: { status: 'unavailable' },
      events: { download: onDownload },
    });
    await fireEvent.click(gone.getByRole('button', { name: 'videoPlayer.downloadOriginal' }));
    expect(onDownload).toHaveBeenCalledTimes(1);
  });
});
