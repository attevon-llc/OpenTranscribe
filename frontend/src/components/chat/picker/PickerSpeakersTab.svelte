<!--
  PickerSpeakersTab.svelte — narrow the conversation to specific speakers.

  The transcript-native filter, and the one that has no equivalent in a generic
  document chat. Because chunks are speaker turns, selecting a speaker makes
  retrieval return *only that person's words* — so "what did Dana commit to?"
  cannot be answered with someone else's sentence about Dana.

  This is a DIFFERENT axis from the other tabs: recordings/collections/tags pick
  which files to search, speakers pick who to listen to within them. Both can be
  combined, and speakers alone is valid ("everything Dana said, anywhere").
-->
<script lang="ts">
  import { translateSpeakerLabel } from '$lib/i18n';
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import axiosInstance from '$lib/axios';
  import { t } from '$stores/app/locale';
  import Spinner from '$components/ui/Spinner.svelte';
  import { createDebouncedHandler } from '$lib/utils/debounce';

  export let selected: string[] = [];

  const dispatch = createEventDispatcher<{ change: string[] }>();

  interface PickerSpeaker {
    uuid: string;
    /** Display name — this is what the search index stores on each chunk. */
    display_name: string;
    name?: string;
    media_count?: number;
  }

  /** How many rows to ask for per query — a screenful; type to narrow further. */
  const PAGE_SIZE = 100;
  /** Debounced so typing a name doesn't fire one request per keystroke. */
  const SEARCH_DEBOUNCE_MS = 300;

  let speakers: PickerSpeaker[] = [];
  let loading = true;
  let searching = false;
  let filter = '';
  const debouncedSearch = createDebouncedHandler(async () => {
    await fetchSpeakers(filter);
    searching = false;
  }, SEARCH_DEBOUNCE_MS);

  $: selectedSet = new Set(selected);

  // Server-side type-to-search (`GET /speakers?for_filter=true&q=...`): the
  // picker used to fetch every filterable speaker once and filter the full
  // list client-side, which does not scale to a large roster (the backend
  // now declines to build one past ~500 distinct names for the same reason —
  // see `services/chat/speaker_resolver.py`). Each request already returns
  // deduplicated, tenant-gated, share-aware display names — exactly the
  // values indexed on each chunk, so the filter matches.
  async function fetchSpeakers(q: string): Promise<void> {
    try {
      const { data } = await axiosInstance.get('/speakers', {
        params: { for_filter: true, q: q.trim() || undefined, limit: PAGE_SIZE },
      });
      const rows: PickerSpeaker[] = Array.isArray(data) ? data : (data?.items ?? []);
      speakers = rows.filter((s) => s.display_name);
    } catch {
      speakers = [];
    }
  }

  onMount(async () => {
    await fetchSpeakers('');
    loading = false;
  });

  onDestroy(() => {
    debouncedSearch.cleanup();
  });

  function scheduleSearch(): void {
    searching = true;
    debouncedSearch.trigger();
  }

  function toggle(name: string): void {
    dispatch(
      'change',
      selectedSet.has(name) ? selected.filter((n) => n !== name) : [...selected, name]
    );
  }
</script>

<div class="picker-tab">
  {#if loading}
    <div class="loading"><Spinner size="small" /></div>
  {:else}
    <p class="tab-hint">{$t('chat.picker.speakersHint')}</p>

    <div class="search-row">
      <input
        class="speaker-filter"
        type="search"
        bind:value={filter}
        on:input={scheduleSearch}
        placeholder={$t('chat.picker.searchSpeakers')}
        aria-label={$t('chat.picker.searchSpeakers')}
      />
      {#if searching}
        <Spinner label={$t('common.loading')} size="small" />
      {/if}
    </div>

    <ul class="picker-list" data-testid="picker-speakers-list">
      {#each speakers as speaker (speaker.uuid)}
        <li>
          <label class="picker-row">
            <input
              type="checkbox"
              checked={selectedSet.has(speaker.display_name)}
              on:change={() => toggle(speaker.display_name)}
              data-testid="picker-speaker-checkbox"
            />
            <span class="row-label">{translateSpeakerLabel(speaker.display_name)}</span>
            {#if speaker.media_count !== undefined}
              <span class="row-count">
                {$t('chat.picker.speakerFileCount', { count: speaker.media_count })}
              </span>
            {/if}
          </label>
        </li>
      {/each}

      {#if speakers.length === 0}
        <li class="empty">{$t('chat.picker.emptySpeakers')}</li>
      {/if}
    </ul>
  {/if}
</div>

<style>
  .picker-tab {
    display: flex;
    flex-direction: column;
    gap: var(--space-2-5);
    min-height: 0;
  }

  .loading {
    display: flex;
    justify-content: center;
    padding: var(--space-8) 0;
  }

  .tab-hint {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    line-height: 1.45;
  }

  .search-row {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .speaker-filter {
    flex: 1;
    min-width: 0;
  }

  .picker-list {
    list-style: none;
    margin: 0;
    padding: 0;
    overflow-y: auto;
    max-height: 38vh;
  }

  .picker-row {
    display: flex;
    align-items: center;
    gap: var(--space-2-5);
    padding: var(--space-2) var(--space-1-5);
    border-radius: var(--radius-md);
    cursor: pointer;
    font-size: var(--font-size-md);
    color: var(--text-color);
  }

  .picker-row:hover {
    background-color: var(--button-hover);
  }

  /* --- selection affordance ---
     A bare native checkbox against a list of similar-looking rows makes the
     selected set genuinely hard to read at a glance. accent-color paints the
     control itself, and the row tint + weight make the selection legible
     without scanning the checkbox column. */
  .picker-row input[type='checkbox'] {
    flex: none;
    width: 1rem;
    height: 1rem;
    accent-color: var(--primary-color);
    cursor: pointer;
  }

  .picker-row:focus-within {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: -2px;
  }

  .picker-row:has(input:checked) {
    background-color: rgba(var(--primary-color-rgb), 0.12);
    font-weight: var(--font-weight-semibold);
  }

  .row-label {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .row-count {
    flex-shrink: 0;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }

  .empty {
    padding: var(--space-6) var(--space-2);
    text-align: center;
    color: var(--text-secondary);
    font-size: var(--font-size-md);
  }
</style>
