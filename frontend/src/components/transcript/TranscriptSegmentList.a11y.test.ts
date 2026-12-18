/**
 * axe `nested-interactive` on the file page: the transcript row was one <button> holding the
 * speaker dropdown's own trigger <button>, so assistive technology lost the inner control.
 * The row is now a plain element; its timestamp is the real seek button, and a click anywhere
 * else in the row still seeks (pointer convenience, word-level seek included).
 */
import { describe, expect, it } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import TranscriptSegmentList from './TranscriptSegmentList.svelte';

const segment = {
  uuid: 's1',
  start_time: 10,
  end_time: 14,
  text: 'hello brave world',
  speaker_label: 'SPEAKER_00',
};

function mount() {
  const clicks: { startTime: number }[] = [];
  const view = render(TranscriptSegmentList, {
    props: {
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
      totalSegments: 1,
    },
    events: { segmentClick: (e: CustomEvent) => clicks.push(e.detail) },
  } as never);
  return { ...view, clicks };
}

describe('transcript row controls', () => {
  it('renders the speaker control and never a button inside a button', () => {
    const { container } = mount();
    expect(container.querySelector('.segment-speaker-wrapper button')).not.toBeNull();
    expect(container.querySelector('button button, [role="button"] button')).toBeNull();
  });

  it('seeks from the timestamp button, the keyboard target of the row', async () => {
    const { container, clicks } = mount();
    const seek = container.querySelector('button.segment-time') as HTMLButtonElement;
    expect(seek.textContent?.trim()).not.toBe('');
    expect(seek.getAttribute('title')).toBe('transcript.jumpToSegment');
    await fireEvent.click(seek);
    expect(clicks).toEqual([{ startTime: 10 }]);
  });

  it('still seeks on a click elsewhere in the row, and not on the speaker control', async () => {
    const { container, clicks } = mount();
    await fireEvent.click(container.querySelector('.segment-text') as HTMLElement);
    expect(clicks).toEqual([{ startTime: 10 }]);
    await fireEvent.click(container.querySelector('.segment-speaker-wrapper') as HTMLElement);
    expect(clicks).toHaveLength(1);
  });
});
