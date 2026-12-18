/**
 * Click a word to seek (plan F-b): a click that lands on a word seeks to that word's start,
 * exactly; anywhere else (no timings, edited text, between words, the keyboard) keeps the
 * segment-level seek. The point-to-word lookup is `transcriptCore/wordPick` (tested there);
 * here it is a stub so the list's use of it is what is pinned.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { createWordTimings } from '$lib/fileDetail/segmentWords';

const pick = vi.hoisted(() => ({ wordIndexAtPoint: vi.fn() }));
vi.mock('$lib/transcriptCore/wordPick', () => pick);

import TranscriptSegmentList from './TranscriptSegmentList.svelte';

const segment = { uuid: 's1', start_time: 10, end_time: 14, text: 'hello brave world' };
const timings = createWordTimings([
  {
    ...segment,
    words: [
      [10, 10.6, 0, 5],
      [11.1, 11.8, 6, 11],
      [12.2, 13, 12, 17],
    ],
  },
]);

const baseProps = {
  file: { uuid: 'f1', transcript_segments: [segment] },
  groupedTranscriptSegments: [
    {
      isOverlapGroup: false,
      startSegmentIndex: 0,
      startTime: 10,
      endTime: 14,
      segments: [segment],
    },
  ],
  diarizationDisabled: true,
  totalSegments: 1,
};

function mount(props: Record<string, unknown>) {
  const clicks: { startTime: number; exact?: boolean }[] = [];
  const view = render(TranscriptSegmentList, {
    props: { ...baseProps, ...props },
    events: { segmentClick: (e: CustomEvent) => clicks.push(e.detail) },
  } as never);
  return { ...view, clicks };
}

beforeEach(() => pick.wordIndexAtPoint.mockReset());

describe('click a word to seek', () => {
  it('seeks exactly to the start of the clicked word', async () => {
    pick.wordIndexAtPoint.mockReturnValue(1);
    const { container, clicks } = mount({ wordTimings: timings });
    await fireEvent.click(container.querySelector('.segment-text') as HTMLElement);
    expect(clicks).toEqual([{ startTime: 11.1, exact: true }]);
  });

  it('keeps the segment-level seek between words', async () => {
    pick.wordIndexAtPoint.mockReturnValue(-1);
    const { container, clicks } = mount({ wordTimings: timings });
    await fireEvent.click(container.querySelector('.segment-text') as HTMLElement);
    expect(clicks).toEqual([{ startTime: 10 }]);
  });

  it('keeps the segment-level seek without timings, and never looks a word up', async () => {
    const { container, clicks } = mount({ wordTimings: null });
    await fireEvent.click(container.querySelector('.segment-text') as HTMLElement);
    expect(clicks).toEqual([{ startTime: 10 }]);
    expect(pick.wordIndexAtPoint).not.toHaveBeenCalled();
  });

  it('keeps the segment-level seek once the segment text was edited after the fetch', async () => {
    pick.wordIndexAtPoint.mockReturnValue(1);
    const edited = { ...segment, text: 'hello there world' };
    const { container, clicks } = mount({
      wordTimings: timings,
      file: { uuid: 'f1', transcript_segments: [edited] },
      groupedTranscriptSegments: [
        { ...baseProps.groupedTranscriptSegments[0], segments: [edited] },
      ],
    });
    await fireEvent.click(container.querySelector('.segment-text') as HTMLElement);
    expect(clicks).toEqual([{ startTime: 10 }]);
  });

  it('seeks to the segment from the keyboard (Enter), which has no point', async () => {
    pick.wordIndexAtPoint.mockReturnValue(1);
    const { container, clicks } = mount({ wordTimings: timings });
    // Enter on a native button arrives as a click with no pointer position.
    await fireEvent.click(container.querySelector('button.segment-time') as HTMLElement);
    expect(clicks).toEqual([{ startTime: 10 }]);
  });
});

describe('the "word timings could not be recomputed" note', () => {
  const note = (container: HTMLElement) => container.querySelector('.word-timing-note');
  const unaligned = createWordTimings([{ ...segment, words: null, words_not_realigned: true }]);

  it('shows on a segment the engine could not re-time after an edit', () => {
    const { container } = mount({ wordTimings: unaligned });
    expect(note(container)?.textContent).toBe('transcript.wordTimingsNotRealigned');
  });

  it('does not show for a timed segment, without timings, or once the text changed again', () => {
    expect(note(mount({ wordTimings: timings }).container)).toBeNull();
    expect(note(mount({ wordTimings: null }).container)).toBeNull();
    const edited = { ...segment, text: 'hello there world' };
    const { container } = mount({
      wordTimings: unaligned,
      file: { uuid: 'f1', transcript_segments: [edited] },
      groupedTranscriptSegments: [
        {
          isOverlapGroup: false,
          startSegmentIndex: 0,
          startTime: 10,
          endTime: 14,
          segments: [edited],
        },
      ],
    });
    expect(note(container)).toBeNull();
  });
});
