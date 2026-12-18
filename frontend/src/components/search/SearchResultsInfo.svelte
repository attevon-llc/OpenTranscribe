<script lang="ts">
  /**
   * The transcript results bar of the search page: hit count and timing, neural-search status,
   * the smart/exact mode switch, the sort control and the "results capped" notice.
   */
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';
  import { searchStore } from '$stores/search/search';
  import SortDropdown, { type SortOption } from '$components/ui/SortDropdown.svelte';

  /** null = loading/unknown */
  export let neuralSearchActive: boolean | null = null;
  /** The bar is transcript-plane only: the summary section has its own count line. */
  export let showTranscriptSection: boolean;

  const dispatch = createEventDispatcher<{
    modechange: string;
    sortchange: { sortBy: string; sortOrder: 'asc' | 'desc' };
  }>();

  const searchSortOptions: SortOption[] = [
    { value: 'relevance', label: 'search.sort.relevance', noDirection: true },
    { value: 'upload_time', label: 'gallery.sort.uploadDate' },
    { value: 'completed_at', label: 'gallery.sort.completedDate' },
    { value: 'filename', label: 'gallery.sort.filename' },
    { value: 'duration', label: 'gallery.sort.duration' },
    { value: 'file_size', label: 'gallery.sort.fileSize' },
  ];

  function formatSearchTime(ms: number): string {
    return (ms / 1000).toFixed(2);
  }
</script>

<!-- Results Info Bar (transcript-plane only — the mode toggle/neural status/sort
     below are all transcript-specific; the summary section has its own count line). -->
{#if showTranscriptSection && $searchStore.query && !$searchStore.isLoading && $searchStore.totalResults >= 0 && $searchStore.results.length > 0}
  <div class="results-info">
    <span class="result-summary">
      {$t($searchStore.totalFilesEstimated ? 'search.results' : 'search.resultsExact', {
        count: $searchStore.totalFiles,
        time: formatSearchTime($searchStore.searchTimeMs),
      })}
    </span>
    <div class="results-controls">
      <!-- Neural search status indicator -->
      {#if neuralSearchActive !== null}
        <div
          class="neural-status"
          class:active={neuralSearchActive}
          title={neuralSearchActive
            ? $t('search.neuralActive')
            : $t('search.neuralInactiveTooltip')}
        >
          <span class="neural-dot"></span>
          <span class="neural-label">
            {neuralSearchActive ? $t('search.neuralActive') : $t('search.neuralInactive')}
          </span>
        </div>
      {/if}
      <!-- Search Mode Toggle -->
      <div class="mode-toggle">
        <button
          class="mode-btn"
          class:active={$searchStore.searchMode === 'hybrid'}
          on:click={() => dispatch('modechange', 'hybrid')}
          title={$t('search.smartModeDesc')}
        >
          {$t('search.smartMode')}
        </button>
        <button
          class="mode-btn"
          class:active={$searchStore.searchMode === 'keyword'}
          on:click={() => dispatch('modechange', 'keyword')}
          title={$t('search.exactModeDesc')}
        >
          {$t('search.exactMode')}
        </button>
      </div>
      <SortDropdown
        sortOptions={searchSortOptions}
        sortBy={$searchStore.sortBy}
        sortOrder={$searchStore.sortOrder}
        ariaLabelKey="search.sort.label"
        align="end"
        on:change={(e) => dispatch('sortchange', e.detail)}
      />
    </div>
  </div>
  {#if $searchStore.resultsCapped}
    <!-- No silent cap (#1076 Q12): the pages walk the top N of a longer list. -->
    <p class="results-cap-notice" role="status">
      {$t('search.resultsCapped', { count: $searchStore.reachableFiles })}
    </p>
  {/if}
{/if}

<style>
  .results-info {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: var(--space-3);
    margin-top: var(--space-4);
    padding-bottom: var(--space-3);
    border-bottom: 1px solid var(--border-color);
  }

  .results-cap-notice {
    margin: var(--space-1) 0 var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .result-summary {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .results-controls {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }

  /* Search Mode Toggle - sliding pill style */
  .mode-toggle {
    display: flex;
    background: var(--hover-color);
    border-radius: var(--radius-lg);
    padding: var(--space-0-5);
    gap: 0;
  }

  .mode-btn {
    padding: var(--space-1-5) var(--space-3);
    background: transparent;
    border: none;
    border-radius: var(--radius-md);
    color: var(--text-secondary);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    white-space: nowrap;
  }

  .mode-btn.active {
    background: var(--primary-color);
    color: var(--text-on-solid);
    box-shadow: var(--shadow-sm);
  }

  .mode-btn:hover:not(.active) {
    color: var(--text-color);
  }

  /* Neural search status indicator */
  .neural-status {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-1) var(--space-2-5);
    border-radius: var(--radius-pill);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    border: 1px solid;
    cursor: default;
    white-space: nowrap;
  }

  .neural-status.active {
    background: rgba(var(--success-color-rgb), 0.08);
    border-color: rgba(var(--success-color-rgb), 0.25);
    color: var(--success-text);
  }

  .neural-status:not(.active) {
    background: rgba(var(--warning-color-rgb), 0.08);
    border-color: rgba(var(--warning-color-rgb), 0.25);
    color: var(--warning-text);
  }

  .neural-dot {
    width: 6px;
    height: 6px;
    border-radius: var(--radius-round);
    background: currentcolor;
    flex-shrink: 0;
  }

  .neural-status.active .neural-dot {
    animation: pulse-dot 2s ease-in-out infinite;
  }

  @keyframes pulse-dot {
    0%,
    100% {
      opacity: 1;
    }
    50% {
      opacity: 0.4;
    }
  }

  .neural-label {
    line-height: 1;
  }

  @media (max-width: 768px) {
    .results-info {
      flex-direction: column;
      align-items: flex-start;
    }

    .results-controls {
      flex-wrap: wrap;
      gap: var(--space-2);
    }
  }
</style>
