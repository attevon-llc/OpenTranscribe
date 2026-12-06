/**
 * The header's follow-playback toggle (WCAG 2.2.2 pause control): pressed while following,
 * pausing detaches, pressing again resumes. The controller is a stand-in whose `pause`/`resume`
 * flip the state the way the real one does, so the toggle's wiring through the list is what runs.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { writable } from 'svelte/store';

const controller = vi.hoisted(() => ({ pause: vi.fn(), resume: vi.fn() }));

vi.mock('$lib/transcriptCore/followScroll', () => ({
  createFollowScroll: () => {
    const state = writable({ following: true, newCount: 0 });
    controller.pause.mockImplementation(() => state.set({ following: false, newCount: 0 }));
    controller.resume.mockImplementation(() => state.set({ following: true, newCount: 0 }));
    return {
      state: { subscribe: state.subscribe },
      follow: vi.fn(),
      resume: controller.resume,
      pause: controller.pause,
      destroy: vi.fn(),
      lineAdded: vi.fn(),
    };
  },
}));

vi.mock('$lib/axios', () => ({
  default: { get: vi.fn().mockResolvedValue({ data: { total: 0, transcript_segments: [] } }) },
  isRequestCancelled: () => false,
}));

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import TranscriptDisplay from './TranscriptDisplay.svelte';

class StubIntersectionObserver {
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
}

const file = {
  uuid: 'file-1',
  status: 'completed',
  transcript_segments: [{ uuid: 'a', start_time: 0, end_time: 5, text: 'hello' }],
  grouped_segments: [
    {
      is_overlap_group: false,
      overlap_group_id: null,
      start_time: 0,
      end_time: 5,
      start_segment_index: 0,
      segment_uuids: ['a'],
    },
  ],
};

beforeEach(() => {
  vi.stubGlobal('IntersectionObserver', StubIntersectionObserver);
  vi.clearAllMocks();
});

describe('TranscriptDisplay follow toggle', () => {
  it('pauses and resumes the auto-scroll, and shows the resume pill while paused', async () => {
    render(TranscriptDisplay, { props: { file, totalSegments: 1, speakerList: [] } });
    await tick();
    const toggle = screen.getByRole('button', { name: 'transcriptView.followPlayback' });
    expect(toggle.getAttribute('aria-pressed')).toBe('true');
    expect(screen.queryByRole('button', { name: 'transcriptView.resumeFollow' })).toBeNull();

    await fireEvent.click(toggle);
    expect(controller.pause).toHaveBeenCalledTimes(1);
    expect(toggle.getAttribute('aria-pressed')).toBe('false');
    expect(screen.getByRole('button', { name: 'transcriptView.resumeFollow' })).toBeTruthy();

    await fireEvent.click(toggle);
    expect(controller.resume).toHaveBeenCalledTimes(1);
    expect(toggle.getAttribute('aria-pressed')).toBe('true');
  });
});
