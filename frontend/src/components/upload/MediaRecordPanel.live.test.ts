/**
 * The recorder offers "transcribe live instead" next to Start, only when live transcription is
 * available, and it navigates to /live (nothing is recorded by this panel in that case).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';

const goto = vi.fn();
vi.mock('$app/navigation', () => ({ goto: (...a: unknown[]) => goto(...a) }));
vi.mock('$app/paths', () => ({ resolve: (path: string) => path }));
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import MediaRecordPanel from './MediaRecordPanel.svelte';
import { liveAvailable } from '$stores/live/liveAvailability';

beforeEach(() => {
  goto.mockClear();
  liveAvailable.set(false);
});

describe('MediaRecordPanel live entry', () => {
  it('is absent when live transcription is not available', () => {
    render(MediaRecordPanel, { props: { recordingSupported: true } });
    expect(screen.queryByTestId('record-live-entry')).toBeNull();
    expect(screen.getByText('uploader.startRecording')).toBeTruthy();
  });

  it('goes to /live when chosen', async () => {
    liveAvailable.set(true);
    render(MediaRecordPanel, { props: { recordingSupported: true } });
    await fireEvent.click(screen.getByTestId('record-live-entry'));
    expect(goto).toHaveBeenCalledWith('/live');
  });
});
