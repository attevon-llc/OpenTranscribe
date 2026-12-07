/**
 * The line above the player that says what the transport is doing (preparing, busy,
 * unavailable) or how the file is being served (transcoded, audio only). Every state has its own
 * copy key; a transport problem wins over a mode notice.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import PlaybackStatusNotice from './PlaybackStatusNotice.svelte';

function view(props: Record<string, unknown>) {
  return render(PlaybackStatusNotice, {
    props: { onRetry: vi.fn(), onDownload: vi.fn(), ...props },
  });
}

describe('PlaybackStatusNotice', () => {
  it('says nothing for a ready original and for a converted audio rendition', () => {
    for (const playbackMode of ['original', null, 'converted']) {
      const { container, unmount } = view({ transport: 'ready', playbackMode });
      expect(container.textContent?.trim()).toBe('');
      unmount();
    }
  });

  it('shows preparing as a polite status', () => {
    const { getByRole } = view({ transport: 'preparing', playbackMode: 'transcoded' });
    expect(getByRole('status').textContent).toContain('videoPlayer.preparingPlayback');
  });

  it('shows busy as an alert with a retry that asks the host to retry', async () => {
    const retry = vi.fn();
    const { getByRole } = view({ transport: 'busy', playbackMode: 'transcoded', onRetry: retry });
    expect(getByRole('alert').textContent).toContain('videoPlayer.playbackBusy');
    await fireEvent.click(getByRole('button', { name: 'common.retry' }));
    expect(retry).toHaveBeenCalledTimes(1);
  });

  it('shows unavailable, from the transport or the mode, with a download that asks the host', async () => {
    for (const props of [
      { transport: 'unavailable', playbackMode: null },
      { transport: 'ready', playbackMode: 'unavailable' },
    ]) {
      const download = vi.fn();
      const { getByRole, unmount } = view({ ...props, onDownload: download });
      expect(getByRole('alert').textContent).toContain('videoPlayer.playbackUnavailable');
      await fireEvent.click(getByRole('button', { name: 'videoPlayer.downloadOriginal' }));
      expect(download).toHaveBeenCalledTimes(1);
      unmount();
    }
  });

  it('notes a transcode and an audio-only fallback when nothing is wrong', () => {
    const transcoded = view({ transport: 'ready', playbackMode: 'transcoded' });
    expect(transcoded.getByRole('status').textContent).toBe('videoPlayer.transcodedNotice');
    transcoded.unmount();
    const audioOnly = view({ transport: 'ready', playbackMode: 'audio_only' });
    expect(audioOnly.getByRole('status').textContent).toBe('videoPlayer.audioOnlyPreview');
  });

  it('lets a transport state win over a mode notice', () => {
    const { queryByText } = view({ transport: 'preparing', playbackMode: 'audio_only' });
    expect(queryByText('videoPlayer.audioOnlyPreview')).toBeNull();
  });
});
