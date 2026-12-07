import { fireEvent, render } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';
import MediaPreparingNotice from './MediaPreparingNotice.svelte';

describe('MediaPreparingNotice', () => {
  it('blocks playback while an administrator-forced mask renders: retry only', async () => {
    const onRetry = vi.fn();
    const { getByText, queryByText } = render(MediaPreparingNotice, {
      props: { forced: true, onRetry, onPlayOriginal: vi.fn() },
    });

    expect(getByText('player.redaction.audioPreparing')).toBeTruthy();
    expect(queryByText('player.redaction.playOriginal')).toBeNull();
    await fireEvent.click(getByText('common.retry'));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("offers the original while only the reader's own opt-in renders", async () => {
    const onPlayOriginal = vi.fn();
    const { getByText } = render(MediaPreparingNotice, {
      props: { forced: false, onRetry: vi.fn(), onPlayOriginal },
    });

    expect(getByText('player.redaction.audioPreparingOptional')).toBeTruthy();
    await fireEvent.click(getByText('player.redaction.playOriginal'));

    expect(onPlayOriginal).toHaveBeenCalledOnce();
  });
});
