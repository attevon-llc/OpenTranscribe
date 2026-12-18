import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/svelte';
import LiveRecordingAssembling from '$components/live/LiveRecordingAssembling.svelte';
import LiveRecordingRecovery from '$components/live/LiveRecordingRecovery.svelte';
import type { LiveRecordingState } from '$lib/api/live';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const pending: LiveRecordingState = {
  session_uuid: '0190c9a2-0000-7000-8000-0000000000aa',
  incomplete: false,
  missing_s: null,
  assembly_failed: false,
  assembling: true,
  recoverable: true,
};

describe('LiveRecordingAssembling', () => {
  it('says the recording is being put together while the server assembles it', () => {
    render(LiveRecordingAssembling, { props: { recording: pending } });
    const note = screen.getByTestId('live-recording-assembling');
    expect(note).toHaveTextContent('This live recording is being prepared');
    expect(note).toHaveTextContent('cannot be played yet');
  });

  it('shows nothing once the recording exists, or for a file that is not a live recording', () => {
    for (const recording of [null, undefined, { ...pending, assembling: false }]) {
      const { unmount } = render(LiveRecordingAssembling, { props: { recording } });
      expect(screen.queryByTestId('live-recording-assembling')).toBeNull();
      unmount();
    }
  });

  it('is what the file page shows, and the replace offer stays back until it has finished', () => {
    const incomplete = { ...pending, incomplete: true, missing_s: 4 };
    render(LiveRecordingRecovery, { props: { recording: incomplete } });
    expect(screen.getByTestId('live-recording-assembling')).toBeInTheDocument();
    expect(screen.queryByTestId('live-recording-recovery')).toBeNull();
  });
});
