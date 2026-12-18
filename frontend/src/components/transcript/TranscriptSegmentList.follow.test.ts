/**
 * Follow playback (plan F-c): the list scrolls to the active row when it changes, never while the
 * reader searches or edits, detaches on the reader's own scroll, and offers a way back: the
 * "Resume auto-scroll" pill, and a click on a row.
 *
 * The follow controller is its own unit (`transcriptCore/followScroll`, tested there); here it is
 * a spy, so these tests pin the list's use of it. jsdom has no element `scrollTo` anyway.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { writable } from 'svelte/store';

const controller = vi.hoisted(() => ({
  state: null as null | { set: (v: { following: boolean; newCount: number }) => void },
  follow: vi.fn(),
  resume: vi.fn(),
  pause: vi.fn(),
  destroy: vi.fn(),
  options: null as null | { mode: string; getTarget: () => HTMLElement | null },
}));

vi.mock('$lib/transcriptCore/followScroll', () => ({
  createFollowScroll: (options: { mode: string; getTarget: () => HTMLElement | null }) => {
    const state = writable({ following: true, newCount: 0 });
    controller.state = state;
    controller.options = options;
    return {
      state: { subscribe: state.subscribe },
      follow: controller.follow,
      resume: controller.resume,
      pause: controller.pause,
      destroy: controller.destroy,
      lineAdded: vi.fn(),
    };
  },
}));

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);

import TranscriptSegmentList from './TranscriptSegmentList.svelte';

const segments = [0, 1, 2].map((i) => ({
  uuid: `s${i}`,
  start_time: i * 5,
  end_time: i * 5 + 5,
  text: `Segment ${i}`,
  speaker_label: 'SPEAKER_00',
}));

const props = {
  file: { uuid: 'f1', transcript_segments: segments },
  groupedTranscriptSegments: segments.map((s, i) => ({
    isOverlapGroup: false,
    startSegmentIndex: i,
    startTime: s.start_time,
    endTime: s.end_time,
    segments: [s],
  })),
  diarizationDisabled: true,
  totalSegments: 3,
};

function markActive(uuid: string) {
  document
    .querySelectorAll('.active-segment')
    .forEach((el) => el.classList.remove('active-segment'));
  document.querySelector(`[data-segment-id="${uuid}"]`)?.classList.add('active-segment');
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('TranscriptSegmentList follows playback', () => {
  it('scrolls to the active row when the playhead moves into a new one, once per row', async () => {
    const { rerender } = render(TranscriptSegmentList, { props: { ...props, currentTime: 0 } });
    await tick();
    markActive('s0');
    await rerender({ currentTime: 1 });
    expect(controller.follow).toHaveBeenCalledTimes(1);
    expect(controller.follow.mock.calls[0]?.[0].getAttribute('data-segment-id')).toBe('s0');

    await rerender({ currentTime: 2 });
    expect(controller.follow).toHaveBeenCalledTimes(1);

    markActive('s1');
    await rerender({ currentTime: 6 });
    expect(controller.follow).toHaveBeenCalledTimes(2);
  });

  it('follows in playback mode, targeting the active row on resume', async () => {
    render(TranscriptSegmentList, { props });
    await tick();
    expect(controller.options?.mode).toBe('playback');
    markActive('s2');
    expect(controller.options?.getTarget()?.getAttribute('data-segment-id')).toBe('s2');
  });

  it('does not move while a search is active or a row is being edited', async () => {
    const { rerender } = render(TranscriptSegmentList, {
      props: { ...props, currentTime: 0, searchQuery: 'seg' },
    });
    await tick();
    markActive('s1');
    await rerender({ currentTime: 6 });
    expect(controller.follow).not.toHaveBeenCalled();

    await rerender({ searchQuery: '', editable: true, editingSegmentId: 's1', currentTime: 7 });
    expect(controller.follow).not.toHaveBeenCalled();
  });

  it('shows the resume pill only while detached, and it re-attaches', async () => {
    render(TranscriptSegmentList, { props });
    await tick();
    expect(screen.queryByRole('button', { name: 'transcriptView.resumeFollow' })).toBeNull();

    controller.state?.set({ following: false, newCount: 0 });
    await tick();
    const pill = screen.getByRole('button', { name: 'transcriptView.resumeFollow' });
    await fireEvent.click(pill);
    expect(controller.resume).toHaveBeenCalledTimes(1);
  });

  it('keeps following after a click on a row (the seek already moved the active row)', async () => {
    const { container } = render(TranscriptSegmentList, { props });
    await tick();
    await fireEvent.click(
      container.querySelector('[data-segment-id="s1"] .segment-content') as HTMLElement
    );
    expect(controller.resume).toHaveBeenCalledTimes(1);
  });

  it('releases the controller when the list goes away', async () => {
    const { unmount } = render(TranscriptSegmentList, { props });
    await tick();
    unmount();
    expect(controller.destroy).toHaveBeenCalledTimes(1);
  });
});
