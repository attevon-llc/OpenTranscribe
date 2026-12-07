/**
 * E-1: the editor opens on the text the list shows, and for a masked segment that is the
 * mask (`[NAME]`), not the original. Saving it would overwrite the original for good, so the
 * Edit button is disabled while a segment shows applied redactions. A revealed segment arrives
 * with no applied spans and stays editable.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render } from '@testing-library/svelte';
import TranscriptSegmentList from './TranscriptSegmentList.svelte';

class StubIntersectionObserver {
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
}

function groupOf(uuid: string, index: number, redactions?: unknown[]) {
  const seg = {
    uuid,
    start_time: index * 5,
    end_time: index * 5 + 5,
    text: index === 0 ? '[NAME] agreed' : 'Segment 1',
    speaker_label: 'SPEAKER_00',
    redactions,
  };
  return {
    isOverlapGroup: false,
    startSegmentIndex: index,
    startTime: seg.start_time,
    endTime: seg.end_time,
    segments: [seg],
  };
}

const groups = [
  groupOf('masked', 0, [{ category: 'pii', entity_type: 'NAME' }]),
  groupOf('plain', 1),
];

describe('TranscriptSegmentList edit affordance for masked segments', () => {
  beforeEach(() => vi.stubGlobal('IntersectionObserver', StubIntersectionObserver));
  afterEach(() => vi.unstubAllGlobals());

  it('disables Edit on a segment that shows applied redactions and keeps it on a plain one', () => {
    const { container } = render(TranscriptSegmentList, {
      props: {
        file: {
          uuid: 'file-1',
          transcript_segments: groups.flatMap((g) => g.segments.slice(0, 1)),
        },
        groupedTranscriptSegments: groups,
        diarizationDisabled: true,
        totalSegments: 2,
        editable: true,
      },
    });
    const editOf = (id: string) =>
      container.querySelector(`[data-segment-id="${id}"] .edit-button`) as HTMLButtonElement;

    expect(editOf('masked').disabled).toBe(true);
    expect(editOf('plain').disabled).toBe(false);
  });
});
