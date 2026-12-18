<script lang="ts">
  /**
   * Query-scoped facets (#1076 SQ-F): how many FILES carry each speaker, tag, language, file type
   * and collection for the current query, plus a monthly histogram. Counts come from
   * `GET /search/facets`, which applies the same per-user scope as the results, and ignore a
   * facet's own selection so several values can be picked within one facet. A click dispatches
   * the same `filter` detail the filter sidebar does, so the page's one filter path runs.
   */
  import { createEventDispatcher, onDestroy } from 'svelte';
  import axiosInstance, { isRequestCancelled } from '$lib/axios';
  import { languageName } from '$lib/fileDetail/audioTracks';
  import { serializeApiParams, type FilterSidebarDetail } from '$lib/mediaSearch/searchParams';
  import {
    barPercent,
    monthBounds,
    monthLabelKey,
    toggleValue,
    type SearchFacets,
  } from '$lib/mediaSearch/facets';
  import FilterChipButton from '$components/ui/FilterChipButton.svelte';
  import { locale, t } from '$stores/app/locale';

  /** `GET /search/facets` parameters, `buildFacetParams` output. */
  export let params: Record<string, unknown>;
  export let selectedSpeakers: string[] = [];
  export let selectedTags: string[] = [];
  export let selectedLanguage: string | null = null;
  export let selectedFileTypes: string[] = [];
  export let selectedCollectionId: string | null = null;
  export let dateFrom = '';

  /** Values shown per facet before "Show more"; the server bounds the total. */
  const COLLAPSED_COUNT = 6;
  const FETCH_DEBOUNCE_MS = 250;

  const dispatch = createEventDispatcher<{ filter: FilterSidebarDetail }>();

  let facets: SearchFacets | null = null;
  let failed = false;
  let expanded: Record<string, boolean> = {};
  let controller: AbortController | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;

  async function load(requestParams: Record<string, unknown>) {
    controller?.abort();
    const mine = new AbortController();
    controller = mine;
    try {
      const res = await axiosInstance.get('/search/facets', {
        params: requestParams,
        signal: mine.signal,
        paramsSerializer: serializeApiParams,
      });
      const data = res.data as Partial<SearchFacets> | undefined;
      if (!data || !Array.isArray(data.speakers) || !Array.isArray(data.dates)) {
        throw new Error('malformed facets response');
      }
      facets = data as SearchFacets;
      failed = false;
    } catch (e: unknown) {
      if (isRequestCancelled(e)) return;
      failed = true;
    } finally {
      if (controller === mine) controller = null;
    }
  }

  // Debounced so a burst of filter clicks sends one request; each new key supersedes the last.
  $: scheduleLoad(JSON.stringify(params));

  function scheduleLoad(key: string) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => void load(JSON.parse(key)), FETCH_DEBOUNCE_MS);
  }

  onDestroy(() => {
    if (timer) clearTimeout(timer);
    controller?.abort();
  });

  function visible<T>(group: string, items: T[]): T[] {
    return expanded[group] ? items : items.slice(0, COLLAPSED_COUNT);
  }

  function toggleExpanded(group: string) {
    expanded = { ...expanded, [group]: !expanded[group] };
  }

  function fileTypeLabel(key: string): string {
    return key === 'audio' ? $t('searchFacets.audio') : $t('searchFacets.video');
  }

  function pickMonth(monthStart: string) {
    const { from, to } = monthBounds(monthStart);
    dispatch('filter', { dates: { from, to } });
  }

  $: histogramMax = Math.max(0, ...(facets?.dates ?? []).map((b) => b.count));
  $: selectedMonth = dateFrom.slice(0, 7);
  $: groups = facets
    ? [
        {
          id: 'speakers',
          title: $t('searchFacets.speakers'),
          items: facets.speakers.map((b) => ({
            key: b.key,
            label: b.key,
            count: b.count,
            selected: selectedSpeakers.includes(b.key),
            pick: () => dispatch('filter', { speaker: toggleValue(selectedSpeakers, b.key) }),
          })),
        },
        {
          id: 'tags',
          title: $t('searchFacets.tags'),
          items: facets.tags.map((b) => ({
            key: b.key,
            label: b.key,
            count: b.count,
            selected: selectedTags.includes(b.key),
            pick: () => dispatch('filter', { tags: toggleValue(selectedTags, b.key) }),
          })),
        },
        {
          id: 'languages',
          title: $t('searchFacets.languages'),
          items: facets.languages.map((b) => ({
            key: b.key,
            label: languageName(b.key, $locale) ?? b.key,
            count: b.count,
            selected: selectedLanguage === b.key,
            pick: () => dispatch('filter', { language: selectedLanguage === b.key ? null : b.key }),
          })),
        },
        {
          id: 'fileTypes',
          title: $t('searchFacets.fileTypes'),
          items: facets.file_types.map((b) => ({
            key: b.key,
            label: fileTypeLabel(b.key),
            count: b.count,
            selected: selectedFileTypes.includes(b.key),
            pick: () => dispatch('filter', { fileTypes: toggleValue(selectedFileTypes, b.key) }),
          })),
        },
        {
          id: 'collections',
          title: $t('searchFacets.collections'),
          items: facets.collections.map((b) => ({
            key: b.uuid,
            label: b.name,
            count: b.count,
            selected: selectedCollectionId === b.uuid,
            pick: () =>
              dispatch('filter', { collectionId: selectedCollectionId === b.uuid ? null : b.uuid }),
          })),
        },
      ].filter((g) => g.items.length > 0)
    : [];
</script>

<section class="search-facets" aria-label={$t('searchFacets.title')}>
  <h2 class="facets-title">{$t('searchFacets.title')}</h2>
  <p class="facets-note">{$t('searchFacets.scopeNote')}</p>

  {#if failed}
    <p class="facets-state" role="status">{$t('searchFacets.unavailable')}</p>
  {:else if facets && groups.length === 0 && facets.dates.length === 0}
    <p class="facets-state">{$t('searchFacets.empty')}</p>
  {/if}

  {#each groups as group (group.id)}
    <div class="facet-group" data-testid={`facet-${group.id}`}>
      <h3 class="facet-heading">{group.title}</h3>
      <div class="facet-chips">
        {#each visible(group.id, group.items) as item (item.key)}
          <FilterChipButton
            selected={item.selected}
            count={item.count}
            showCheck
            on:click={item.pick}
          >
            {item.label}
          </FilterChipButton>
        {/each}
      </div>
      {#if group.items.length > COLLAPSED_COUNT}
        <button
          type="button"
          class="facet-more"
          aria-expanded={!!expanded[group.id]}
          on:click={() => toggleExpanded(group.id)}
        >
          {expanded[group.id] ? $t('searchFacets.showLess') : $t('searchFacets.showMore')}
        </button>
      {/if}
    </div>
  {/each}

  {#if facets && facets.dates.length > 0}
    <div class="facet-group" data-testid="facet-dates">
      <h3 class="facet-heading">{$t('searchFacets.dates')}</h3>
      <ul class="histogram">
        {#each visible('dates', [...facets.dates].reverse()) as bucket (bucket.key)}
          <li>
            <button
              type="button"
              class="bar-row"
              class:selected={selectedMonth === monthLabelKey(bucket.key)}
              aria-pressed={selectedMonth === monthLabelKey(bucket.key)}
              on:click={() => pickMonth(bucket.key)}
            >
              <span class="bar-label">{monthLabelKey(bucket.key)}</span>
              <span class="bar-track" aria-hidden="true">
                <span class="bar-fill" style="width: {barPercent(bucket.count, histogramMax)}%"
                ></span>
              </span>
              <span class="bar-count">{bucket.count}</span>
            </button>
          </li>
        {/each}
      </ul>
      {#if facets.dates.length > COLLAPSED_COUNT}
        <button
          type="button"
          class="facet-more"
          aria-expanded={!!expanded['dates']}
          on:click={() => toggleExpanded('dates')}
        >
          {expanded['dates'] ? $t('searchFacets.showLess') : $t('searchFacets.showMore')}
        </button>
      {/if}
    </div>
  {/if}
</section>

<style>
  .search-facets {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding: var(--space-3) 0;
    border-bottom: 1px solid var(--border-color);
  }

  .facets-title {
    margin: 0;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .facets-note,
  .facets-state {
    margin: 0;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .facet-heading {
    margin: 0 0 var(--space-1-5);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .facet-chips {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1-5);
  }

  .facet-more {
    margin-top: var(--space-1-5);
    padding: 0;
    background: none;
    border: none;
    color: var(--primary-on-surface);
    font-size: var(--font-size-xs);
    cursor: pointer;
  }

  .histogram {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .bar-row {
    display: grid;
    grid-template-columns: 4.5rem 1fr auto;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    padding: var(--space-0-5) var(--space-1);
    background: none;
    border: 1px solid transparent;
    border-radius: var(--radius-sm);
    color: var(--text-color);
    font-size: var(--font-size-xs);
    cursor: pointer;
  }

  .bar-row:hover {
    background-color: var(--hover-color);
  }

  .bar-row.selected {
    border-color: var(--primary-color);
  }

  .bar-track {
    height: 0.5rem;
    background-color: var(--border-color);
    border-radius: var(--radius-sm);
    overflow: hidden;
  }

  .bar-fill {
    display: block;
    height: 100%;
    background-color: var(--primary-color);
  }

  .bar-count {
    min-width: 2ch;
    text-align: end;
    color: var(--text-secondary);
  }

  .facet-more:focus-visible,
  .bar-row:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
  }
</style>
