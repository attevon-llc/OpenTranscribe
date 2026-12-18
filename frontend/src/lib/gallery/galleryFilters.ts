/**
 * The gallery page's filter state as one value: what the filter panel edits, what the query is
 * built from, and what the gallery store keeps so a back navigation finds the same list.
 */
import type { GalleryState } from '$stores/gallery/gallery';
import type { FilterPanelDetail, GalleryQueryState } from './galleryQuery';

export type GalleryFilters = Omit<
  GalleryQueryState,
  'cursor' | 'pageSize' | 'hiddenMode' | 'held'
> & {
  /** UUID of the collection the list is narrowed to. */
  selectedCollectionId: string | null;
};

/** Nothing selected, newest upload first. Fresh values per call. */
export function emptyFilters(): GalleryFilters {
  return {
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
  };
}

type StoredFilters = Pick<
  GalleryState,
  | 'filterSearchQuery'
  | 'filterSelectedTags'
  | 'filterSelectedSpeakers'
  | 'filterSelectedCollectionId'
  | 'filterDateRange'
  | 'filterDurationRange'
  | 'filterSelectedFileTypes'
  | 'filterSelectedStatuses'
  | 'filterOwnershipFilter'
  | 'filterSelectedOwners'
  | 'filterSortBy'
  | 'filterSortOrder'
>;

/** The filters the store kept, copied so editing them never writes through to the store. */
export function filtersFromState(state: StoredFilters): GalleryFilters {
  return {
    searchQuery: state.filterSearchQuery,
    selectedTags: [...state.filterSelectedTags],
    selectedSpeakers: [...state.filterSelectedSpeakers],
    selectedCollectionId: state.filterSelectedCollectionId,
    dateRange: { ...state.filterDateRange },
    durationRange: { ...state.filterDurationRange },
    selectedFileTypes: [...state.filterSelectedFileTypes],
    selectedStatuses: [...state.filterSelectedStatuses],
    ownershipFilter: state.filterOwnershipFilter,
    selectedOwners: [...state.filterSelectedOwners],
    sortBy: state.filterSortBy,
    sortOrder: state.filterSortOrder,
  };
}

/**
 * The filters after a filter-panel event. The basic facets are always in the event; an advanced
 * facet the event leaves out keeps its current value.
 */
export function filtersWithPanelDetail(
  current: GalleryFilters,
  detail: FilterPanelDetail
): GalleryFilters {
  return {
    ...current,
    searchQuery: detail.search,
    selectedTags: detail.tags,
    selectedSpeakers: detail.speaker,
    selectedCollectionId: detail.collectionId,
    dateRange: detail.dates,
    durationRange: detail.durationRange ?? current.durationRange,
    selectedFileTypes: detail.fileTypes ?? current.selectedFileTypes,
    selectedStatuses: detail.statuses ?? current.selectedStatuses,
    ownershipFilter: detail.ownership ?? current.ownershipFilter,
    selectedOwners: detail.owners ?? current.selectedOwners,
  };
}
