import { describe, expect, it } from 'vitest';
import { barPercent, buildFacetParams, monthBounds, toggleValue } from '$lib/mediaSearch/facets';

const state = {
  sortBy: 'upload_time',
  sortOrder: 'asc' as const,
  searchMode: 'keyword',
  selectedSources: ['content' as const],
  selectedSpeakers: ['Ann'],
  selectedTags: [],
  selectedCollectionId: 'c-1',
  selectedLanguage: 'en',
  selectedFileTypes: ['audio'],
  dateFrom: '2026-01-01',
  dateTo: '',
  durationRange: { min: 5, max: null },
  pageSize: 20,
};

describe('buildFacetParams', () => {
  it('carries every selection and no paging, ordering or source choice', () => {
    const params = buildFacetParams('budget', state);
    expect(params).toMatchObject({
      q: 'budget',
      speakers: ['Ann'],
      collection_uuid: 'c-1',
      language: 'en',
      file_type: ['audio'],
      date_from: '2026-01-01',
      min_duration: 5,
    });
    for (const key of ['page', 'page_size', 'sort_by', 'sort_order', 'search_mode', 'sources']) {
      expect(params).not.toHaveProperty(key);
    }
  });
});

describe('toggleValue', () => {
  it('adds a missing value and removes a present one', () => {
    expect(toggleValue(['a'], 'b')).toEqual(['a', 'b']);
    expect(toggleValue(['a', 'b'], 'a')).toEqual(['b']);
  });
});

describe('monthBounds', () => {
  it('spans the whole month, including a 29-day February', () => {
    const { from, to } = monthBounds('2028-02-01T00:00:00.000Z');
    expect(from.toISOString().slice(0, 10)).toBe('2028-02-01');
    expect(to.toISOString().slice(0, 10)).toBe('2028-02-29');
  });
});

describe('barPercent', () => {
  it('scales to the largest bucket with a visible minimum', () => {
    expect(barPercent(50, 50)).toBe(100);
    expect(barPercent(1, 1000)).toBe(3);
    expect(barPercent(0, 0)).toBe(0);
  });
});
