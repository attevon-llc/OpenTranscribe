<script lang="ts">
  import { createEventDispatcher, onMount, onDestroy } from 'svelte';
  import FilterSpeakers from './FilterSpeakers.svelte';
  import FilterTags from './FilterTags.svelte';
  import FilterOwnership from './FilterOwnership.svelte';
  import RangeSlider from 'svelte-range-slider-pips';
  import '$styles/range-slider-dual.css';
  import DateRangePicker from '$components/ui/DateRangePicker.svelte';
  import FilterChipButton from '$components/ui/FilterChipButton.svelte';
  import { loadLibraryMetadata } from '$lib/gallery/filterData';
  import { latestOnly } from '$lib/utils/latestOnly';
  import {
    isDurationChipActive as chipActive,
    rangeFromValues,
    toggleItem,
    chipRange,
    visibleDurationChips as visibleChipsFor,
    type DurationChip,
  } from '$lib/gallery/filterChips';
  import CollectionsFilter from '$components/collections/CollectionsFilter.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import { t, locale } from '$stores/locale';
  import { getLanguageDirection } from '$lib/i18n/languages';
  import { DURATION_CHIP_KEYS, labelFor } from '$lib/i18n/keyMaps';
  import { createDebouncedHandler } from '$lib/utils/debounce';
  import { formatClock } from '$lib/utils/formatting';

  // Props
  // The filename/title search lives in the gallery toolbar (`GalleryHeader`)
  // and on /search's own query box, never in this sidebar. The prop stays only
  // so the `filter` event keeps echoing the page's current search text back to
  // the route handler unchanged.
  export let searchQuery = '';

  export let selectedTags: string[] = [];

  export let selectedSpeakers: string[] = [];

  export let dateRange: { from: Date | null; to: Date | null } = { from: null, to: null };

  export let selectedCollectionId: string | null = null;
  // Transcript language (#453). Options come from /files/metadata-filters, which
  // now returns the distinct languages of the user's own library — a static list
  // of every language the engine supports would offer filters that match nothing.
  export let selectedLanguage: string | null = null;

  // Duration range for filtering
  export let durationRange: { min: number | null; max: number | null } = {
    min: null,
    max: null,
  };

  // Server-provided min/max values for sliders.
  //
  // ⚠️ These are PLACEHOLDERS until `/files/metadata-filters` answers, and the
  // sliders are not rendered before then (#744). A slider drawn against the
  // fabricated 0–3600 range emits a `durationRange` measured in a scale the
  // library does not use: on a library of two-minute files every position of
  // the handle matches every file, which is exactly what "the duration filter
  // does nothing" looked like. The same applied permanently when the request
  // FAILED — the old catch set `metadataLoaded = true` and carried on with the
  // seed, so the control silently described a library that did not exist.
  let durationBounds = { min: 0, max: 3600 };
  let metadataLoaded = false;
  let errorMetadata: string | null = null;

  // Slider values (two-element arrays for dual handles)
  let durationSliderValues: [number, number] = [0, 3600];

  export let selectedFileTypes: string[] = []; // ['audio', 'video']

  export let selectedStatuses: string[] = []; // ['pending', 'processing', 'completed', 'error']

  export let ownershipFilter: 'all' | 'mine' | 'shared' = 'all';

  // Specific-owner filter (issue #966) — orthogonal to `ownershipFilter` above:
  // a searchable multi-select of the individual owners whose files the caller
  // can already see, layered on top of the coarse all/mine/shared bucket
  // rather than replacing it (the backend applies it as an additional
  // predicate — see `resolve_owner_user_ids`/`apply_owner_filter`).
  export let selectedOwners: string[] = []; // Owner UUIDs

  // `GET /search` has no notion of a specific-owner filter (it ranks
  // OpenSearch hits, not `/files` rows), so the search page hides the owner
  // dropdown (the Mine/Shared chips above it stay) — rendering a control that
  // silently does nothing would be worse than not rendering it.
  export let showOwnerFilter = true;

  // Component refs
  let collectionsFilterRef: CollectionsFilter | undefined;

  // Available options for filters
  const availableFileTypes = ['audio', 'video'];
  const availableStatuses = ['pending', 'processing', 'completed', 'error'];

  // Event dispatcher
  const dispatch = createEventDispatcher();

  // Debounce infrastructure for auto-triggering filters
  const DEBOUNCE_DELAY = 400;
  let isInitialized = false;
  const debouncedApply = createDebouncedHandler(() => applyFilters(), DEBOUNCE_DELAY);

  // Previous values for reactive change detection
  let prevCollectionId = selectedCollectionId;
  let prevLanguage = selectedLanguage;

  function triggerFiltersImmediate() {
    debouncedApply.cleanup();
    applyFilters();
  }

  function triggerFiltersDebounced() {
    debouncedApply.trigger();
  }

  onDestroy(() => {
    debouncedApply.cleanup();
  });

  // Reactive watcher for collection selection (immediate)
  // Immediate, not debounced: a select is a discrete choice, like the collection
  // filter beside it. Debouncing is for the free-text box.
  function applyLanguageChange(language: string | null, initialized: boolean) {
    if (!initialized || language === prevLanguage) return;
    prevLanguage = language;
    triggerFiltersImmediate();
  }

  function applyCollectionChange(collectionId: string | null, initialized: boolean) {
    if (!initialized || collectionId === prevCollectionId) return;
    prevCollectionId = collectionId;
    triggerFiltersImmediate();
  }

  $: applyLanguageChange(selectedLanguage, isInitialized);
  $: applyCollectionChange(selectedCollectionId, isInitialized);

  // The metadata load keeps only its newest outcome (`latestOnly`): a superseded load leaves the
  // section to the newer one, and a cancelled one is not an error.
  const metadataLoad = latestOnly(loadLibraryMetadata);

  /** The shared picker owns its own open/closing state and date formatting. */
  function handleDateRangeChange(event: CustomEvent<{ from: Date | null; to: Date | null }>) {
    dateRange = { from: event.detail.from, to: event.detail.to };
    triggerFiltersImmediate();
  }

  /**
   * Clear date range filter
   */
  function clearDateRange() {
    // `DateRangePicker` resets its own plugin state when both ends go null.
    dateRange = { from: null, to: null };
    triggerFiltersImmediate();
  }

  let availableLanguages: string[] = [];

  async function fetchMediaMetadata() {
    errorMetadata = null;
    const outcome = await metadataLoad();
    if (outcome.kind === 'ok') {
      const data = outcome.value;
      if (data.durationBounds) {
        durationBounds = data.durationBounds;
        // Only reset slider if user hasn't set a filter
        if (durationRange.min === null && durationRange.max === null) {
          durationSliderValues = [durationBounds.min, durationBounds.max];
        }
      }
      availableLanguages = data.languages;
      metadataLoaded = true;
    } else if (outcome.kind === 'error') {
      console.error('Error fetching media metadata:', outcome.cause);
      // Deliberately NOT `metadataLoaded = true` (#744): sliders drawn against the seed bounds
      // silently match every file. Show the failure and offer a retry instead.
      metadataLoaded = false;
      errorMetadata = outcome.message;
    }
  }

  function handleDurationSliderChange(e: CustomEvent<{ values: number[] }>) {
    const [min, max] = e.detail.values;
    if (min === undefined || max === undefined) return;
    durationRange = rangeFromValues(min, max, durationBounds);
    triggerFiltersDebounced();
  }

  $: visibleDurationChips = visibleChipsFor(durationBounds);

  const isDurationChipActive = (chip: DurationChip): boolean =>
    chipActive(chip, durationBounds, durationRange);

  function selectDurationChip(chip: DurationChip) {
    const [min, max] = chipRange(chip, durationBounds);
    durationSliderValues = [min, max];
    durationRange = rangeFromValues(min, max, durationBounds);
    // Discrete choice, unlike the debounced free-drag slider.
    triggerFiltersImmediate();
  }

  function toggleFileType(fileType: string) {
    selectedFileTypes = toggleItem(selectedFileTypes, fileType);
    triggerFiltersImmediate();
  }

  function toggleStatus(status: string) {
    selectedStatuses = toggleItem(selectedStatuses, status);
    triggerFiltersImmediate();
  }

  // Apply filters
  function applyFilters() {
    dispatch('filter', {
      search: searchQuery,
      tags: selectedTags,
      speaker: selectedSpeakers,
      collectionId: selectedCollectionId,
      language: selectedLanguage,
      dates: dateRange,
      durationRange,
      fileTypes: selectedFileTypes,
      statuses: selectedStatuses,
      ownership: ownershipFilter,
      owners: selectedOwners,
    });
  }

  // Reset filters
  function resetFilters() {
    // Temporarily disable reactive watchers to prevent intermediate triggers
    isInitialized = false;

    searchQuery = '';
    selectedTags = [];
    selectedSpeakers = [];
    selectedCollectionId = null;
    selectedLanguage = null;
    dateRange = { from: null, to: null };
    durationRange = { min: null, max: null };
    selectedFileTypes = [];
    selectedStatuses = [];
    ownershipFilter = 'all';
    selectedOwners = [];

    // Reset sliders to full bounds
    durationSliderValues = [durationBounds.min, durationBounds.max];

    // Sync prev values so watchers don't fire on re-enable
    prevCollectionId = null;

    // Clear any pending debounce
    debouncedApply.cleanup();

    dispatch('reset');

    // Re-enable reactive watchers after the current tick
    setTimeout(() => {
      isInitialized = true;
    }, 0);
  }

  // Public method to refresh collections
  export function refreshCollections() {
    if (collectionsFilterRef && collectionsFilterRef.fetchCollections) {
      collectionsFilterRef.fetchCollections();
    }
  }

  // Push-based cache invalidation listener: the speaker, tag and owner facets refresh
  // themselves; the library metadata (duration bounds, languages) is this component's.
  function handleCacheInvalidation(event: Event) {
    const scope = (event as CustomEvent).detail?.scope;
    if (scope === 'metadata' || scope === 'files' || scope === 'all') void fetchMediaMetadata();
  }

  onMount(() => {
    void fetchMediaMetadata();

    // Listen for push-based cache invalidation from WebSocket
    window.addEventListener('cache-invalidated', handleCacheInvalidation);

    // Restore slider positions from filter props
    if (durationRange.min !== null || durationRange.max !== null) {
      durationSliderValues = [
        durationRange.min ?? durationBounds.min,
        durationRange.max ?? durationBounds.max,
      ];
    }

    // Sync prev values and enable reactive watchers after mount
    prevCollectionId = selectedCollectionId;
    setTimeout(() => {
      isInitialized = true;
    }, 0);

    return () => {
      window.removeEventListener('cache-invalidated', handleCacheInvalidation);
    };
  });
</script>

<div class="filter-sidebar">
  <div class="filter-header">
    <h2>{$t('filter.title')}</h2>
    <div class="header-buttons">
      <button class="reset-button" on:click={resetFilters} title={$t('filter.resetTooltip')}>
        {$t('filter.reset')}
      </button>
    </div>
  </div>

  <!-- Section order is settled (#750 item 26, owner decision 2026-10-11): the
       sections that mirror a list-view column come first in that column's
       order (Type, Speakers, Duration, Date, Status), then the sections with
       no column (Tags, Collections, Language), then Ownership last. The
       file-size filter was removed on purpose; size is a proxy for duration. -->

  <!-- File Type -->
  <div class="filter-section">
    <h3>{$t('filter.fileType')}</h3>
    <div class="file-type-list">
      {#each availableFileTypes as fileType (fileType)}
        <FilterChipButton
          class="file-type-button"
          selected={selectedFileTypes.includes(fileType)}
          on:click={() => toggleFileType(fileType)}
          title={$t('filter.fileTypeTooltip', { type: fileType })}
        >
          <svelte:fragment slot="icon">
            {#if fileType === 'video'}
              <svg
                xmlns="http://www.w3.org/2000/svg"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="1.5"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <polygon points="23 7 16 12 23 17 23 7"></polygon>
                <rect x="1" y="5" width="15" height="14" rx="2" ry="2"></rect>
              </svg>
            {:else if fileType === 'audio'}
              <svg
                xmlns="http://www.w3.org/2000/svg"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="1.5"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"></path>
                <path d="M19 10v2a7 7 0 0 1-14 0v-2"></path>
                <line x1="12" y1="19" x2="12" y2="23"></line>
                <line x1="8" y1="23" x2="16" y2="23"></line>
              </svg>
            {/if}
          </svelte:fragment>
          {fileType === 'audio' ? $t('common.audio') : $t('common.video')}
        </FilterChipButton>
      {/each}
    </div>
  </div>

  <FilterSpeakers
    {selectedSpeakers}
    on:change={(e) => {
      selectedSpeakers = e.detail;
      triggerFiltersImmediate();
    }}
  />

  <!-- Duration range + quick chips.
       Gated on `metadataLoaded` (#744): a range control whose bounds are the
       hardcoded seed rather than the library's real min/max emits a filter
       every file satisfies, which reads as "the slider does nothing". The
       quick chips (#750 item 8) share the exact same null-at-bounds
       conversion as the slider so the two controls never disagree about what
       is filtered. -->
  {#if errorMetadata}
    <div class="filter-section">
      <h3>{$t('common.duration')}</h3>
      <EmptyState
        icon="warning"
        title={$t('filter.rangesLoadFailed')}
        description={$t('filter.rangesLoadFailedHelp')}
        padding="12px 0"
      >
        <button class="retry-button" data-testid="metadata-retry" on:click={fetchMediaMetadata}>
          {$t('filter.retry')}
        </button>
      </EmptyState>
    </div>
  {:else if !metadataLoaded}
    <div class="filter-section">
      <h3>{$t('common.duration')}</h3>
      <p class="loading-text">{$t('filter.loadingRanges')}</p>
    </div>
  {:else}
    <div class="filter-section">
      <h3>{$t('common.duration')}</h3>
      {#if visibleDurationChips.length > 0}
        <div class="duration-chip-list">
          {#each visibleDurationChips as chip (chip.code)}
            <FilterChipButton
              selected={isDurationChipActive(chip)}
              on:click={() => selectDurationChip(chip)}
            >
              {labelFor($t, DURATION_CHIP_KEYS, chip.code)}
            </FilterChipButton>
          {/each}
        </div>
      {/if}
      <div class="slider-labels">
        <span>{formatClock(durationSliderValues[0])}</span>
        <span>{formatClock(durationSliderValues[1])}</span>
      </div>
      <div class="slider-wrapper slider-dual">
        <RangeSlider
          bind:values={durationSliderValues}
          min={durationBounds.min}
          max={durationBounds.max}
          step={durationBounds.max > 7200 ? 60 : durationBounds.max > 600 ? 30 : 10}
          range
          pushy
          reversed={getLanguageDirection($locale) === 'rtl'}
          ariaLabels={[$t('filter.durationMin'), $t('filter.durationMax')]}
          on:change={handleDurationSliderChange}
        />
      </div>
    </div>
  {/if}

  <div class="filter-section">
    <div class="section-header-row">
      <h3>{$t('filter.dateRange')}</h3>
      {#if dateRange.from || dateRange.to}
        <button
          class="clear-inline-btn"
          on:click|stopPropagation={clearDateRange}
          title={$t('filter.clearDates')}
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <line x1="18" y1="6" x2="6" y2="18"></line>
            <line x1="6" y1="6" x2="18" y2="18"></line>
          </svg>
        </button>
      {/if}
    </div>
    <DateRangePicker from={dateRange.from} to={dateRange.to} on:change={handleDateRangeChange} />
  </div>

  <!-- Processing Status -->
  <div class="filter-section">
    <h3>{$t('filter.processingStatus')}</h3>
    <div class="status-list">
      {#each availableStatuses as status (status)}
        <FilterChipButton
          class="status-button"
          selected={selectedStatuses.includes(status)}
          on:click={() => toggleStatus(status)}
          title={$t('filter.statusTooltip', { status })}
        >
          {status === 'pending'
            ? $t('common.pending')
            : status === 'processing'
              ? $t('common.processing')
              : status === 'completed'
                ? $t('common.completed')
                : status === 'error'
                  ? $t('common.error')
                  : status.charAt(0).toUpperCase() + status.slice(1)}
        </FilterChipButton>
      {/each}
    </div>
  </div>

  <FilterTags
    {selectedTags}
    on:change={(e) => {
      selectedTags = e.detail;
      triggerFiltersImmediate();
    }}
  >
    <slot name="tags-leading" slot="tags-leading" />
  </FilterTags>

  <div class="filter-section">
    <h3>{$t('filter.collections')}</h3>
    <CollectionsFilter bind:selectedCollectionId bind:this={collectionsFilterRef} />
  </div>

  <!-- Transcript language (#453). Rendered only when the library actually holds more
       than one, so a single-language user never sees a filter that can do nothing. -->
  {#if availableLanguages.length > 1}
    <div class="filter-section">
      <h3>{$t('filter.language')}</h3>
      <div class="file-type-list">
        {#each availableLanguages as lang (lang)}
          <FilterChipButton
            class="file-type-button"
            selected={selectedLanguage === lang}
            on:click={() => (selectedLanguage = selectedLanguage === lang ? null : lang)}
            title={$t('filter.languageTooltip', { language: lang })}
          >
            {lang.toUpperCase()}
          </FilterChipButton>
        {/each}
      </div>
    </div>
  {/if}

  <FilterOwnership
    {ownershipFilter}
    {selectedOwners}
    {showOwnerFilter}
    on:ownership={(e) => {
      ownershipFilter = e.detail;
      triggerFiltersImmediate();
    }}
    on:owners={(e) => {
      selectedOwners = e.detail;
      triggerFiltersImmediate();
    }}
  />

  <!-- Page-specific sections after the shared facets (the gallery's hidden-files chips). -->
  <slot />
</div>

<style>
  .filter-sidebar {
    background-color: var(--surface-color);
    border-radius: var(--radius-lg);
    padding: var(--space-3);
    box-shadow: var(--shadow-sm);
    display: flex;
    flex-direction: column;
    /* #750 items 3+4: more breathing room between sections, and a thinner,
       fully-opaque divider reads as more structure than the old thick faded
       one at less distance. */
    gap: var(--space-6);
  }

  .filter-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: var(--space-2);
  }

  .filter-header h2 {
    font-size: var(--font-size-base);
    font-weight: var(--font-weight-semibold);
    margin: 0;
  }

  .header-buttons {
    display: flex;
    gap: var(--space-2);
    align-items: center;
  }

  .reset-button {
    background-color: var(--background-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    color: var(--text-secondary);
    padding: var(--space-1) var(--space-3);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-regular);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .reset-button:hover:not(:disabled) {
    background-color: var(--hover-color);
    border-color: var(--primary-color);
  }

  .reset-button:active:not(:disabled) {
    transform: scale(1);
  }

  .filter-sidebar :global(.filter-section) {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    position: relative;
  }

  .filter-sidebar :global(.filter-section:not(:first-child)) {
    padding-top: var(--space-1);
  }

  .filter-sidebar :global(.filter-section:not(:first-child)::before) {
    content: '';
    position: absolute;
    top: -0.75rem;
    inset-inline: 0;
    height: 1px;
    background: var(--border-color);
    opacity: 1;
  }

  .filter-sidebar :global(.filter-section h3) {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
    margin: 0;
  }

  /* Section header with inline clear button */
  .section-header-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  .clear-inline-btn {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 22px;
    height: 22px;
    padding: 0;
    border: none;
    border-radius: var(--radius-round);
    background-color: var(--background-color);
    color: var(--text-secondary);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .clear-inline-btn:hover {
    background-color: var(--hover-color);
    color: var(--text-color);
  }

  .filter-sidebar :global(.dropdown-section) {
    margin-top: var(--space-3);
  }

  .filter-sidebar :global(.loading-text),
  .filter-sidebar :global(.empty-text) {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    margin: 0;
  }

  /* The range slider library has no RTL mode (its handles are placed from the left edge), so
     the scale reads left to right in every language, like the player's sliders, and is
     `reversed` in RTL. */
  .slider-labels {
    display: flex;
    justify-content: space-between;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    margin-bottom: var(--space-1);
    font-variant-numeric: tabular-nums;
  }

  /* The row follows the document direction so the min label sits at inline-start, over the
     min handle (the slider is `reversed` in RTL); each clock keeps its digits left to right. */
  .slider-labels span {
    direction: ltr;
    unicode-bidi: isolate;
  }

  .slider-wrapper {
    direction: ltr;
    padding: 0 var(--space-1);
    font-size: var(--font-size-xs);
  }

  /* Retry control for a facet whose fetch failed — an empty facet must never
     be the way an outage looks (#743a). Global inside the sidebar so the child
     facets (CollectionsFilter) render the same control. */
  .filter-sidebar :global(.retry-button) {
    background-color: var(--background-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    color: var(--text-color);
    padding: var(--space-1) var(--space-3);
    font-size: var(--font-size-xs);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .filter-sidebar :global(.retry-button:hover) {
    background-color: var(--hover-color);
    border-color: var(--primary-color);
  }

  /* Chip rows. Per-chip visual styling (background, border, selected state)
     now lives entirely in `ui/FilterChipButton.svelte` (#750) — these five
     lists used to each carry their own copy of the same button CSS. */
  .filter-sidebar :global(.tags-list),
  .filter-sidebar :global(.speakers-list),
  .filter-sidebar :global(.file-type-list),
  .filter-sidebar :global(.status-list),
  .filter-sidebar :global(.ownership-list),
  .filter-sidebar :global(.duration-chip-list) {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    margin-top: var(--space-2);
  }

  .filter-sidebar :global(.duration-chip-list) {
    margin-top: 0;
    margin-bottom: var(--space-2);
  }

  /* Input help text */
  .filter-sidebar :global(.input-help) {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    margin-top: var(--space-1);
    display: block;
    font-style: italic;
  }
</style>
