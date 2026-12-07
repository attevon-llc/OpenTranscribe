/** Shared fixtures for the `TranscriptDisplay` header and loader tests. */

/** jsdom has no IntersectionObserver; the list builds two. */
export class StubIntersectionObserver {
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
}

/** A completed file with one segment, in the wire shape the display resolves groups from. */
export const oneSegmentFile = {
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
