import { describe, it, expect } from 'vitest';
import { emptyFilters, filtersFromState, filtersWithPanelDetail } from './galleryFilters';

const stored = {
  filterSearchQuery: 'budget',
  filterSelectedTags: ['t1'],
  filterSelectedSpeakers: ['s1'],
  filterSelectedCollectionId: 'c1',
  filterDateRange: { from: new Date('2026-01-01T00:00:00Z'), to: null },
  filterDurationRange: { min: 60, max: null },
  filterSelectedFileTypes: ['audio'],
  filterSelectedStatuses: ['completed'],
  filterOwnershipFilter: 'mine' as const,
  filterSelectedOwners: ['o1'],
  filterSortBy: 'title',
  filterSortOrder: 'asc' as const,
};

describe('filtersFromState', () => {
  it('restores every stored filter and the sort', () => {
    expect(filtersFromState(stored)).toEqual({
      searchQuery: 'budget',
      selectedTags: ['t1'],
      selectedSpeakers: ['s1'],
      selectedCollectionId: 'c1',
      dateRange: stored.filterDateRange,
      durationRange: { min: 60, max: null },
      selectedFileTypes: ['audio'],
      selectedStatuses: ['completed'],
      ownershipFilter: 'mine',
      selectedOwners: ['o1'],
      sortBy: 'title',
      sortOrder: 'asc',
    });
  });

  it('copies lists and ranges, so an edit does not write through to the store', () => {
    const filters = filtersFromState(stored);
    filters.selectedTags.push('t2');
    filters.durationRange.min = 0;
    filters.dateRange.to = new Date();
    expect(stored.filterSelectedTags).toEqual(['t1']);
    expect(stored.filterDurationRange.min).toBe(60);
    expect(stored.filterDateRange.to).toBeNull();
  });
});

describe('emptyFilters', () => {
  it('selects nothing and sorts newest upload first', () => {
    expect(emptyFilters()).toEqual({
      searchQuery: '',
      selectedTags: [],
      selectedSpeakers: [],
      selectedCollectionId: null,
      dateRange: { from: null, to: null },
      durationRange: { min: null, max: null },
      selectedFileTypes: [],
      selectedStatuses: [],
      ownershipFilter: 'all',
      selectedOwners: [],
      sortBy: 'upload_time',
      sortOrder: 'desc',
    });
  });

  it('returns fresh values each call', () => {
    emptyFilters().selectedTags.push('x');
    expect(emptyFilters().selectedTags).toEqual([]);
  });
});

describe('filtersWithPanelDetail', () => {
  const current = filtersFromState(stored);
  const basic = {
    search: '',
    tags: [],
    speaker: ['s9'],
    collectionId: null,
    dates: { from: null, to: null },
  };

  it('takes the basic facets from the event and keeps the advanced ones it leaves out', () => {
    expect(filtersWithPanelDetail(current, basic)).toEqual({
      ...current,
      searchQuery: '',
      selectedTags: [],
      selectedSpeakers: ['s9'],
      selectedCollectionId: null,
      dateRange: { from: null, to: null },
    });
  });

  it('takes each advanced facet the event carries, and never touches the sort', () => {
    const next = filtersWithPanelDetail(current, {
      ...basic,
      durationRange: { min: null, max: 30 },
      fileTypes: [],
      statuses: ['error'],
      ownership: 'all',
      owners: [],
    });
    expect(next.durationRange).toEqual({ min: null, max: 30 });
    expect(next.selectedFileTypes).toEqual([]);
    expect(next.selectedStatuses).toEqual(['error']);
    expect(next.ownershipFilter).toBe('all');
    expect(next.selectedOwners).toEqual([]);
    expect([next.sortBy, next.sortOrder]).toEqual(['title', 'asc']);
  });
});
