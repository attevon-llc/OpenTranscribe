/**
 * `search/+page.svelte` issues `GET /search` from `performSearch`, called
 * automatically from `onMount` when the URL carries a `q` param. Before issue
 * #904 unit 6, it ALSO called `prefetchNextSearchPage` (`$lib/gallery/prefetch`),
 * which set a 1-second `setTimeout` to silently issue a second `GET /search`
 * for the next page — a request nothing ever read (`$lib/api/apiCache`'s
 * `search:...:page:N` key had no reader), so every result page cost two
 * backend hits. That function and its call site are now deleted; this test
 * pins the fix by asserting exactly one `/search` call, using fake timers to
 * advance well past the deleted prefetch's 1000ms delay — without the timer
 * advance this test would pass vacuously even with the dead code still
 * present, since the assertion would run before the timer ever fired.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render } from '@testing-library/svelte';
import { tick } from 'svelte';

vi.mock('$lib/axios');

vi.mock('$stores/locale');

import { mockSearchPageModules } from '$testMocks/searchPageMocks';

mockSearchPageModules({
  stubs: [
    '$components/search/SearchResultCard.svelte',
    '$components/search/SummaryResultCard.svelte',
    '$components/gallery/FilterSidebar.svelte',
    '$components/search/RetrievalQualityNotice.svelte',
  ],
});
const { default: Page } = await import('./+page.svelte');
import { mockAxios } from '$testMocks/serviceMocks';

let neuralAvailable = false;

beforeEach(() => {
  vi.clearAllMocks();
  neuralAvailable = false;
  mockAxios.get.mockImplementation((url: string) => {
    if (url === '/search') {
      return Promise.resolve({
        data: {
          query: 'roadmap',
          results: [{ file_id: 'f1', file_uuid: 'f1', filename: 'a.mp3', title: 'a', matches: [] }],
          // Deliberately > one page's worth: the deleted prefetch guarded
          // itself on `totalPages > pageNum`, so a single-page result would
          // pass this test vacuously (the old code would never schedule its
          // timer at all, regardless of whether the call site was removed).
          total_results: 100,
          total_files: 100,
          page: 1,
          page_size: 20,
          total_pages: 5,
          search_time_ms: 1.0,
          filters_applied: {},
          search_mode: 'hybrid',
        },
      });
    }
    if (url === '/search/models/neural') {
      return Promise.resolve({
        data: { neural_enabled: true, active_model_id: null, semantic_available: neuralAvailable },
      });
    }
    return Promise.resolve({ data: {} });
  });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('search/+page — exactly one request per search (issue #904 unit 6)', () => {
  it('issues exactly one GET /search, even well past the deleted prefetch timer window', async () => {
    vi.useFakeTimers();

    render(Page);

    // Flush the microtasks the automatic onMount search kicks off.
    for (let i = 0; i < 25; i++) {
      await Promise.resolve();
      await tick();
    }

    // Advance well past the deleted prefetch's 1000ms delay. If a stray timer
    // were still scheduled, this is what would fire its second /search call.
    await vi.advanceTimersByTimeAsync(5000);

    const searchCalls = mockAxios.get.mock.calls.filter(([url]) => url === '/search');
    expect(searchCalls).toHaveLength(1);
  });
});

describe('search/+page — semantic badge follows semantic_available', () => {
  async function settle() {
    for (let i = 0; i < 25; i++) {
      await Promise.resolve();
      await tick();
    }
  }

  it('shows the active label when semantic_available is true although active_model_id is null', async () => {
    neuralAvailable = true;
    const { container } = render(Page);
    await settle();
    expect(container.textContent).toContain('search.neuralActive');
  });

  it('shows the inactive label when semantic_available is false', async () => {
    const { container } = render(Page);
    await settle();
    expect(container.textContent).not.toContain('search.neuralActive');
  });
});
