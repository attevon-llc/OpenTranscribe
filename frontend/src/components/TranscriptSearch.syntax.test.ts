/**
 * The in-file find bar applies the SAME parse the results page searched by (#1076 SQ-H).
 *
 * `/search/count` returns the server's parse of the query (`query_syntax.parse_query`, via
 * `query_view.match_view`); the find bar only applies it to the loaded text. Before this it
 * matched the raw query string literally, so `"next quarter" -budget` found nothing in a file
 * the results page had just listed.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import { tick } from 'svelte';
import TranscriptDisplay from './TranscriptDisplay.svelte';

const count = vi.hoisted(() => vi.fn());
vi.mock('$lib/axios', () => ({
  default: { get: count },
  isRequestCancelled: () => false,
}));

class StubIntersectionObserver {
  observe() {}
  disconnect() {}
  unobserve() {}
  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
}

function segment(uuid: string, index: number, text: string) {
  return {
    uuid,
    start_time: index * 5,
    end_time: index * 5 + 5,
    text,
    speaker_id: 'spk-1',
    speaker_label: 'SPEAKER_01',
    resolved_speaker_name: 'Guest Three',
    speaker: { uuid: 'spk-1', name: 'SPEAKER_01', display_name: 'Guest Three' },
  };
}

function group(uuid: string, index: number) {
  return {
    is_overlap_group: false,
    overlap_group_id: null as string | null,
    start_time: index * 5,
    end_time: index * 5 + 5,
    start_segment_index: index,
    segment_uuids: [uuid],
  };
}

const TEXTS = ['the next quarter plan', 'next quarter budget', 'next year, a quarter later'];

function makeFile() {
  return {
    uuid: 'file-1',
    status: 'completed',
    transcript_segments: TEXTS.map((text, i) => segment(`s${i}`, i, text)),
    grouped_segments: TEXTS.map((_, i) => group(`s${i}`, i)),
  };
}

async function typeQuery(value: string) {
  await fireEvent.click(document.querySelector('.search-trigger-button')!);
  await tick();
  const input = document.querySelector('.transcript-search input') as HTMLInputElement;
  await fireEvent.input(input, { target: { value } });
  await tick();
}

describe('find bar applies the server-parsed query', () => {
  beforeEach(() => {
    vi.stubGlobal('IntersectionObserver', StubIntersectionObserver);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    count.mockReset();
  });

  it('marks a phrase and skips segments holding an excluded word', async () => {
    count.mockResolvedValue({
      data: {
        total: 2,
        query: {
          include: [{ text: 'next quarter', phrase: true, prefix: false }],
          exclude: [{ text: 'budget', phrase: false, prefix: false }],
        },
      },
    });
    render(TranscriptDisplay, {
      props: { totalSegments: 3, speakerList: [], file: makeFile() },
    });

    await typeQuery('"next quarter" -budget');

    await vi.waitFor(() =>
      expect(document.querySelectorAll('.transcript-search-highlight')).toHaveLength(1)
    );
    expect(document.querySelector('.transcript-search-highlight')?.textContent).toBe(
      'next quarter'
    );
    expect(
      document.querySelector('[data-segment-id="s0"] .transcript-search-highlight')
    ).toBeTruthy();
    expect(count).toHaveBeenCalledWith(
      '/search/count',
      expect.objectContaining({
        params: { q: '"next quarter" -budget', file_uuid: 'file-1' },
      })
    );
  });

  it('keeps matching the query as one literal word when the parse is unavailable', async () => {
    count.mockRejectedValue(new Error('offline'));
    render(TranscriptDisplay, {
      props: { totalSegments: 3, speakerList: [], file: makeFile() },
    });

    await typeQuery('next quarter');
    await vi.waitFor(() => expect(count).toHaveBeenCalled());
    await tick();

    expect(document.querySelectorAll('.transcript-search-highlight')).toHaveLength(2);
  });

  it('opens on a query handed in by a link and applies its parse', async () => {
    count.mockResolvedValue({
      data: {
        total: 2,
        query: {
          include: [{ text: 'next quarter', phrase: true, prefix: false }],
          exclude: [{ text: 'budget', phrase: false, prefix: false }],
        },
      },
    });
    render(TranscriptDisplay, {
      props: {
        totalSegments: 3,
        speakerList: [],
        file: makeFile(),
        initialSearchQuery: '"next quarter" -budget',
      },
    });
    await tick();

    const input = document.querySelector('.transcript-search input') as HTMLInputElement;
    expect(input.value).toBe('"next quarter" -budget');
    await vi.waitFor(() =>
      expect(document.querySelectorAll('.transcript-search-highlight')).toHaveLength(1)
    );
  });
});
