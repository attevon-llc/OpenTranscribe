<script lang="ts">
  /**
   * The Tags facet of the filter sidebar: the six most used tags as chips plus a searchable
   * dropdown. Owns its own load and push-invalidation refresh. The page's own pseudo-tags
   * (the gallery's computed "Legal hold" chip) arrive through the `tags-leading` slot.
   */
  import { createEventDispatcher, onMount } from 'svelte';
  import FilterChipButton from '$components/ui/FilterChipButton.svelte';
  import SearchableMultiSelect from '$components/ui/SearchableMultiSelect.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import { loadTags } from '$lib/gallery/filterData';
  import { toggleItem } from '$lib/gallery/filterChips';
  import { latestOnly } from '$lib/utils/latestOnly';
  import type { TagWithCount } from '$lib/types/tag';
  import { t } from '$stores/locale';

  /** Tag names the filter currently holds. */
  export let selectedTags: string[] = [];

  const dispatch = createEventDispatcher<{ change: string[] }>();

  /** The option shape SearchableMultiSelect expects (its own `Option` type is component-local). */
  type MultiSelectOption = { id: string; name: string; count: number };

  let allTags: TagWithCount[] = [];
  let loadingTags = false;
  let errorTags: string | null = null;

  $: dropdownTags = allTags.map(
    (tag): MultiSelectOption => ({
      id: tag.uuid,
      name: tag.name,
      count: tag.usage_count || 0,
    })
  );

  $: selectedTagIds = allTags
    .filter((tag) => selectedTags.includes(tag.name))
    .map((tag) => tag.uuid);

  // Only the newest load's outcome lands (`latestOnly`).
  const tagsLoad = latestOnly(loadTags);

  async function fetchTags() {
    loadingTags = true;
    errorTags = null;
    const outcome = await tagsLoad();
    if (outcome.kind === 'superseded') return;
    loadingTags = false;
    if (outcome.kind === 'ok') {
      allTags = outcome.value;
    } else if (outcome.kind === 'error') {
      console.error('[FilterSidebar] Error fetching tags:', outcome.cause);
      allTags = [];
      errorTags = outcome.message;
    }
  }

  function toggleTag(tag: string) {
    dispatch('change', toggleItem(selectedTags, tag));
  }

  function handleTagSelect(event: CustomEvent) {
    const tag = allTags.find((t) => t.uuid === event.detail.id);
    if (tag && !selectedTags.includes(tag.name)) dispatch('change', [...selectedTags, tag.name]);
  }

  function handleTagDeselect(event: CustomEvent) {
    const tag = allTags.find((t) => t.uuid === event.detail.id);
    if (tag)
      dispatch(
        'change',
        selectedTags.filter((t) => t !== tag.name)
      );
  }

  // Push-based cache invalidation from the WebSocket.
  function handleCacheInvalidation(event: Event) {
    const scope = (event as CustomEvent).detail?.scope;
    if (scope === 'tags' || scope === 'all') void fetchTags();
  }

  onMount(() => {
    void fetchTags();
    window.addEventListener('cache-invalidated', handleCacheInvalidation);
    return () => window.removeEventListener('cache-invalidated', handleCacheInvalidation);
  });
</script>

<div class="filter-section">
  <h3>{$t('filter.tags')}</h3>
  <!-- A page's own pseudo-tags, shown whatever the tag list's state (the gallery's computed
       "Legal hold" chip). Search passes nothing. -->
  <slot name="tags-leading" />
  {#if loadingTags}
    <p class="loading-text">{$t('filter.loadingTags')}</p>
  {:else if errorTags}
    <EmptyState
      icon="warning"
      title={$t('filter.tagsLoadFailed')}
      description={$t('filter.facetLoadFailedHelp')}
      padding="12px 0"
    >
      <button class="retry-button" data-testid="tags-retry" on:click={fetchTags}>
        {$t('filter.retry')}
      </button>
    </EmptyState>
  {:else if allTags.length === 0}
    <p class="empty-text">{$t('filter.noTagsCreated')}</p>
  {:else}
    <div class="tags-list">
      {#each allTags.slice(0, 6) as tag (tag.name)}
        <FilterChipButton
          class="tag-button"
          selected={selectedTags.includes(tag.name)}
          count={tag.usage_count || null}
          on:click={() => toggleTag(tag.name)}
          title={$t('filter.tagTooltip', {
            tag: tag.name,
            count: tag.usage_count ? $t('filter.tagUsedInFiles', { count: tag.usage_count }) : '',
          })}
        >
          {tag.name}
        </FilterChipButton>
      {/each}
    </div>
    {#if allTags.length > 0}
      <div class="dropdown-section">
        <SearchableMultiSelect
          options={dropdownTags}
          selectedIds={selectedTagIds}
          placeholder={$t('filter.selectTagsPlaceholder')}
          maxHeight="300px"
          showCounts={true}
          on:select={handleTagSelect}
          on:deselect={handleTagDeselect}
        />
      </div>
    {/if}
  {/if}
</div>
