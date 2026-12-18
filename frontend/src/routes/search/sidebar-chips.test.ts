import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/svelte';
import { tick } from 'svelte';

vi.mock('$lib/axios');

vi.mock('svelte-range-slider-pips', () => ({
  default: function RangeSliderStub() {
    return { $set: () => {}, $destroy: () => {} };
  },
}));

vi.mock('$stores/locale');

import { mockSearchPageModules } from '$testMocks/searchPageMocks';

mockSearchPageModules({
  stubs: [
    '$components/search/SearchResultCard.svelte',
    '$components/search/SummaryResultCard.svelte',
    '$components/search/RetrievalQualityNotice.svelte',
  ],
});
const { default: Page } = await import('./+page.svelte');
const { default: GalleryFilterPanel } = await import(
  '$components/gallery/GalleryFilterPanel.svelte'
);
const { searchStore } = await import('$stores/search/search');
import { mockAxios } from '$testMocks/serviceMocks';
import { defined } from '$testMocks/defined';

beforeEach(() => {
  vi.clearAllMocks();
  mockAxios.get.mockImplementation((url: string) => {
    if (url === '/search') {
      return Promise.resolve({
        data: {
          query: 'roadmap',
          results: [],
          total_results: 0,
          total_files: 0,
          page: 1,
          page_size: 20,
          total_pages: 1,
          search_time_ms: 1.0,
          filters_applied: {},
          search_mode: 'hybrid',
        },
      });
    }
    if (url === '/search/models/neural') {
      return Promise.resolve({ data: { neural_enabled: false, active_model_id: null } });
    }
    if (url.startsWith('/collections')) {
      return Promise.resolve({ data: { items: [], limit: 1000, next_cursor: null } });
    }
    if (url.startsWith('/tags') || url.startsWith('/speakers')) {
      return Promise.resolve({ data: [] });
    }
    return Promise.resolve({ data: {} });
  });
});

async function settle() {
  for (let i = 0; i < 25; i++) {
    await Promise.resolve();
    await tick();
  }
}

describe('search/+page — source chips (issue #1197)', () => {
  it('exposes each source as a pressed toggle with a distinct selected state and a check', async () => {
    const { container } = render(Page);
    await settle();

    const group = container.querySelector('.source-toggle') as HTMLElement;
    const chips = Array.from(group.querySelectorAll('button'));
    expect(chips).toHaveLength(4);
    for (const chip of chips) {
      expect(chip).toHaveAttribute('aria-pressed', 'true');
      expect(chip).toHaveClass('selected');
      expect(chip.querySelector('.filter-chip-check')).not.toBeNull();
    }

    await fireEvent.click(defined(chips[1]));
    await settle();
    // Re-query: a search round-trip may re-render the row, so the old node is stale.
    const after = Array.from(container.querySelectorAll('.source-toggle button'));
    expect(after[1]).toHaveAttribute('aria-pressed', 'false');
    expect(after[1]).not.toHaveClass('selected');
    expect(defined(after[1]).querySelector('.filter-chip-check')).toBeNull();
    expect(after[0]).toHaveAttribute('aria-pressed', 'true');
  });
});

describe('search/+page — sidebar (issue #1197)', () => {
  it('has no "Search files" input in its sidebar', async () => {
    const { container } = render(Page);
    await settle();
    expect(container.querySelector('.filter-content')).not.toBeNull();
    expect(screen.queryByText('filter.searchFiles')).toBeNull();
    expect(screen.queryByPlaceholderText('filter.searchPlaceholder')).toBeNull();
  });

  it('uses the shared FilterPanelToggle with the same markup as the gallery panel', async () => {
    const { container } = render(Page);
    await settle();
    const searchBtn = container.querySelector('.filter-toggle-btn') as HTMLElement;
    const gallery = render(GalleryFilterPanel, {
      props: {
        showFilters: true,
        searchQuery: '',
        selectedTags: [],
        selectedSpeakers: [],
        selectedCollectionId: null,
        dateRange: { from: null, to: null },
        durationRange: { min: null, max: null },
        selectedFileTypes: [],
        selectedStatuses: [],
        ownershipFilter: 'all',
      },
    });
    const galleryBtn = gallery.container.querySelector('.filter-toggle-btn') as HTMLElement;
    expect(searchBtn.outerHTML.replace(/svelte-\w+/g, '')).toBe(
      galleryBtn.outerHTML.replace(/svelte-\w+/g, '')
    );
    expect(searchBtn).toHaveAttribute('aria-expanded', 'true');
    await fireEvent.click(searchBtn);
    expect(searchBtn).toHaveAttribute('aria-expanded', 'false');
  });
});

describe('search/+page — no file-size filter (UX review #750 item 29)', () => {
  it('never sends min_file_size/max_file_size, even if the store still holds a range', async () => {
    // The control is gone, so nothing can set a range any more; a stale value
    // injected straight into the store must not leak into the request either.
    searchStore.setFilters({ fileSizeRange: { min: 5, max: 50 } } as never);
    render(Page);
    await settle();

    const searchCalls = mockAxios.get.mock.calls.filter(([url]) => url === '/search');
    expect(searchCalls.length).toBeGreaterThan(0);
    for (const [, config] of searchCalls) {
      expect(config.params).not.toHaveProperty('min_file_size');
      expect(config.params).not.toHaveProperty('max_file_size');
    }
  });
});
