/**
 * `SearchResultsInfo` is the transcript results bar split out of the search page: it shows only
 * when a transcript search has hits, and reports the user's mode choice to the page.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { flushSync, mount } from 'svelte';

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

import SearchResultsInfo from './SearchResultsInfo.svelte';
import { searchStore } from '$stores/search/search';
import { searchHit } from './searchTestFixtures';
import { defined } from '$testMocks/defined';

function withHits() {
  searchStore.reset();
  searchStore.setQuery('ship');
  searchStore.setResults({
    query: 'ship',
    results: [searchHit()],
    total_results: 1,
    total_files: 1,
    page: 1,
    page_size: 20,
    total_pages: 1,
    search_time_ms: 12,
    filters_applied: {},
    search_mode: 'hybrid',
  } as never);
}

beforeEach(() => searchStore.reset());

describe('SearchResultsInfo', () => {
  it('renders nothing without hits or without the transcript section', () => {
    const { container } = render(SearchResultsInfo, { props: { showTranscriptSection: true } });
    expect(container.querySelector('.results-info')).toBeNull();
    withHits();
    const hidden = render(SearchResultsInfo, { props: { showTranscriptSection: false } });
    expect(hidden.container.querySelector('.results-info')).toBeNull();
    expect(get(searchStore).results).toHaveLength(1);
  });

  it('reports the chosen mode and shows the neural status', async () => {
    withHits();
    const container = document.createElement('div');
    document.body.appendChild(container);
    const modes: string[] = [];
    mount(SearchResultsInfo, {
      target: container,
      props: { showTranscriptSection: true, neuralSearchActive: true },
      events: { modechange: (e: CustomEvent<string>) => modes.push(e.detail) },
    });
    flushSync();
    const buttons = container.querySelectorAll('.mode-btn');
    await fireEvent.click(defined(buttons[1]));
    expect(modes).toEqual(['keyword']);
    expect(container.querySelector('.neural-status.active')).not.toBeNull();
  });
});
