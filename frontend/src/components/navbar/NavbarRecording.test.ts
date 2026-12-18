/**
 * `NavbarRecording` is the recording indicator split out of `Navbar.svelte`: absent without a
 * recording, a live indicator while one runs, and a controls popup that opens on click and
 * closes on an outside click.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import { tick } from 'svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import NavbarRecording from './NavbarRecording.svelte';
import { recordingStore } from '$stores/live/recording';

function setRecording(patch: Record<string, unknown>) {
  recordingStore.update((state) => ({ ...state, ...patch }));
}

beforeEach(() => {
  setRecording({ hasActiveRecording: false, isRecording: false, isPaused: false });
});

describe('NavbarRecording', () => {
  it('renders nothing while there is no recording', () => {
    const { container } = render(NavbarRecording);
    expect(container.querySelector('.recording-container')).toBeNull();
  });

  it('shows a live indicator and toggles the popup, closing it on an outside click', async () => {
    setRecording({ hasActiveRecording: true, isRecording: true, recordingDuration: 5 });
    const { container } = render(NavbarRecording);
    await tick();
    const indicator = container.querySelector('.recording-indicator') as HTMLElement;
    expect(indicator.classList.contains('recording-live')).toBe(true);
    expect(container.querySelector('.recording-controls-popup')).toBeNull();

    await fireEvent.click(indicator);
    expect(container.querySelector('.recording-controls-popup')).not.toBeNull();

    await fireEvent.click(document.body);
    expect(container.querySelector('.recording-controls-popup')).toBeNull();
  });
});
