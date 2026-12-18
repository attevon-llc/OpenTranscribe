/**
 * The module mocks the `routes/search/+page` suites share, registered in one place. A suite calls
 * `mockSearchPageModules({ stubs })` and then imports the page (and anything else that reaches a
 * mocked module) dynamically: `vi.doMock` is not hoisted and applies to the next import
 * (https://vitest.dev/api/vi#vi-domock). `$lib/axios` and `$stores/locale` stay as hoisted
 * `vi.mock` calls in the suite.
 */
import { vi } from 'vitest';

/** `goto` of the mocked `$app/navigation`; a suite asserts the URL the page wrote. */
export const mockGoto = vi.fn();

/** Child panels every search-page suite replaces with a component that renders nothing. */
const COMMON_STUBS = [
  '$components/transcript/TranscriptViewModal.svelte',
  '$components/search/SearchPagination.svelte',
  '$components/summary/SummaryModal.svelte',
  '$components/search/SearchAutocomplete.svelte',
  '$components/ui/SortDropdown.svelte',
  '$components/player/FloatingPreviewPlayer.svelte',
  '$components/ui/CardGridSkeleton.svelte',
];

/**
 * Mocks navigation, the page URL (`url`), the media-URL client and the child panels: the common
 * ones plus `stubs`. The suites scope to the page's own request and URL behaviour, not to
 * whether each child panel renders.
 */
export function mockSearchPageModules(options: { stubs: string[]; url?: string }): void {
  const url = new URL(options.url ?? 'http://localhost/search?q=roadmap');
  vi.doMock('$app/navigation', () => ({ goto: mockGoto, beforeNavigate: vi.fn() }));
  vi.doMock('$app/state', () => ({ page: { url } }));
  vi.doMock('$lib/api/mediaUrl', () => ({
    getMediaStreamUrl: vi.fn(),
    getCachedUrlInfo: () => null,
    createUrlRefresher: () => ({ stop: vi.fn() }),
    clearMediaUrlCache: vi.fn(),
  }));
  for (const path of [...COMMON_STUBS, ...options.stubs]) {
    vi.doMock(path, () => ({ default: () => () => {} }));
  }
}
