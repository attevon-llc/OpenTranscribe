/**
 * Word timings: located per segment, rejected once the text changed, and fetched page by page.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const axiosGet = vi.hoisted(() => vi.fn());
vi.mock('$lib/axios', () => ({ default: { get: axiosGet } }));

import { createWordTimings, fetchWordTimings } from './segmentWords';

const worded = (uuid: string, text: string) => ({
  uuid,
  text,
  words: [
    [0, 0.5, 0, 5],
    [0.5, 1, 6, 11],
  ] as [number, number, number, number][],
});

describe('createWordTimings', () => {
  it('builds the index for a segment whose text still matches', () => {
    const timings = createWordTimings([worded('a', 'hello world')]);
    const index = timings.indexFor('a', 'hello world');
    expect(index?.starts.length).toBe(2);
    expect(timings.indexFor('a', 'hello world')).toBe(index);
  });

  it('answers null for an unknown segment and for text edited since the fetch', () => {
    const timings = createWordTimings([worded('a', 'hello world')]);
    expect(timings.indexFor('b', 'hello world')).toBeNull();
    expect(timings.indexFor('a', 'hello there')).toBeNull();
  });

  it('skips segments without words', () => {
    const timings = createWordTimings([
      { uuid: 'a', text: 'x', words: null },
      { uuid: 'b', text: 'y' },
    ]);
    expect(timings.size).toBe(0);
  });

  it('answers null when the offsets do not fit the text (fail-safe)', () => {
    const timings = createWordTimings([{ uuid: 'a', text: 'hi', words: [[0, 1, 0, 9]] }]);
    expect(timings.indexFor('a', 'hi')).toBeNull();
  });
});

describe('notRealigned', () => {
  const unaligned = { uuid: 'a', text: 'hello world', words: null, words_not_realigned: true };

  it('is true for a segment the engine could not re-time, while its text is the fetched one', () => {
    const timings = createWordTimings([unaligned]);
    expect(timings.notRealigned('a', 'hello world')).toBe(true);
    expect(timings.indexFor('a', 'hello world')).toBeNull();
  });

  it('is false for an unknown segment, a timed one, and text edited since the fetch', () => {
    const timings = createWordTimings([unaligned, worded('b', 'hi there')]);
    expect(timings.notRealigned('zz', 'hello world')).toBe(false);
    expect(timings.notRealigned('b', 'hi there')).toBe(false);
    expect(timings.notRealigned('a', 'hello again')).toBe(false);
  });

  it('is false when the server did not say so (a segment with no timings at all)', () => {
    const timings = createWordTimings([{ uuid: 'a', text: 'x', words: null }]);
    expect(timings.notRealigned('a', 'x')).toBe(false);
  });
});

describe('fetchWordTimings', () => {
  beforeEach(() => axiosGet.mockReset());

  it('requests include=words and follows next_segment_cursor to the last page', async () => {
    axiosGet
      .mockResolvedValueOnce({
        data: {
          total_segments: 3,
          transcript_segments: [worded('a', 'hello world'), worded('b', 'hello world')],
          next_segment_cursor: 'c2',
        },
      })
      .mockResolvedValueOnce({
        data: {
          total_segments: 3,
          transcript_segments: [worded('c', 'hello world')],
          next_segment_cursor: null,
        },
      });
    const timings = await fetchWordTimings({ fileId: 'f1', showOriginal: false });
    expect(timings.size).toBe(3);
    expect(axiosGet).toHaveBeenCalledTimes(2);
    expect(axiosGet.mock.calls[1]?.[1].params.segment_cursor).toBe('c2');
    const first = axiosGet.mock.calls[0];
    expect(first?.[0]).toBe('/files/f1/segments');
    expect(first?.[1].params).toMatchObject({ include: 'words' });
    expect(first?.[1].params).not.toHaveProperty('segment_cursor');
  });

  it('asks for the unmasked transcript when the reader shows the original', async () => {
    axiosGet.mockResolvedValue({ data: { total_segments: 0, transcript_segments: [] } });
    await fetchWordTimings({ fileId: 'f1', showOriginal: true });
    expect(axiosGet.mock.calls[0]?.[1].params.redact).toBe(false);
  });
});
