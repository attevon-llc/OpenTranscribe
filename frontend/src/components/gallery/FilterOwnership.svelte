<script lang="ts">
  /**
   * The Ownership facet of the filter sidebar: the coarse All / Mine / Shared chips and, when
   * `showOwnerFilter`, a searchable dropdown of the specific owners whose files the caller can
   * already see (issue #966). Owns the owners load and its push-invalidation refresh.
   */
  import { createEventDispatcher, onMount } from 'svelte';
  import FilterChipButton from '$components/ui/FilterChipButton.svelte';
  import SearchableMultiSelect from '$components/ui/SearchableMultiSelect.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import { loadOwners, ownerLabel, type OwnerOption } from '$lib/gallery/filterData';
  import { latestOnly } from '$lib/utils/latestOnly';
  import { t } from '$stores/locale';

  export let ownershipFilter: 'all' | 'mine' | 'shared' = 'all';
  /** Owner UUIDs. Orthogonal to `ownershipFilter`: the backend applies it as an extra predicate. */
  export let selectedOwners: string[] = [];
  /**
   * `GET /search` has no notion of a specific-owner filter (it ranks OpenSearch hits, not `/files`
   * rows), so the search page hides the dropdown — a control that silently does nothing would be
   * worse than none.
   */
  export let showOwnerFilter = true;

  const dispatch = createEventDispatcher<{
    ownership: 'all' | 'mine' | 'shared';
    owners: string[];
  }>();

  let allOwners: OwnerOption[] = [];
  let loadingOwners = false;
  let errorOwners: string | null = null;

  $: dropdownOwners = allOwners.map((owner) => ({
    id: owner.uuid,
    name: ownerLabel(owner),
  }));

  // Only the newest load's outcome lands (`latestOnly`).
  const ownersLoad = latestOnly(loadOwners);

  async function fetchOwners() {
    if (!showOwnerFilter) return;
    loadingOwners = true;
    errorOwners = null;
    const outcome = await ownersLoad();
    if (outcome.kind === 'superseded') return;
    loadingOwners = false;
    if (outcome.kind === 'ok') {
      allOwners = outcome.value;
    } else if (outcome.kind === 'error') {
      console.error('[FilterSidebar] Error fetching owners:', outcome.cause);
      allOwners = [];
      errorOwners = outcome.message;
    }
  }

  function setOwnershipFilter(value: 'all' | 'mine' | 'shared') {
    dispatch('ownership', value);
  }

  function handleOwnerSelect(event: CustomEvent) {
    const ownerUuid = event.detail.id;
    if (!selectedOwners.includes(ownerUuid)) dispatch('owners', [...selectedOwners, ownerUuid]);
  }

  function handleOwnerDeselect(event: CustomEvent) {
    dispatch(
      'owners',
      selectedOwners.filter((o) => o !== event.detail.id)
    );
  }

  // Push-based cache invalidation from the WebSocket. Owner visibility changes with the files a
  // caller can see (a new upload) and with collection sharing.
  function handleCacheInvalidation(event: Event) {
    const scope = (event as CustomEvent).detail?.scope;
    if (scope === 'files' || scope === 'collections' || scope === 'all') void fetchOwners();
  }

  onMount(() => {
    void fetchOwners();
    window.addEventListener('cache-invalidated', handleCacheInvalidation);
    return () => window.removeEventListener('cache-invalidated', handleCacheInvalidation);
  });
</script>

<div class="filter-section">
  <h3>{$t('filter.ownership')}</h3>
  <div class="ownership-list">
    <FilterChipButton
      class="ownership-button"
      selected={ownershipFilter === 'all'}
      on:click={() => setOwnershipFilter('all')}
    >
      {$t('filter.allFiles')}
    </FilterChipButton>
    <FilterChipButton
      class="ownership-button"
      selected={ownershipFilter === 'mine'}
      on:click={() => setOwnershipFilter('mine')}
    >
      {$t('filter.myFiles')}
    </FilterChipButton>
    <FilterChipButton
      class="ownership-button"
      selected={ownershipFilter === 'shared'}
      on:click={() => setOwnershipFilter('shared')}
    >
      {$t('filter.sharedWithMe')}
    </FilterChipButton>
  </div>
  {#if showOwnerFilter}
    {#if loadingOwners}
      <p class="loading-text">{$t('filter.loadingOwners')}</p>
    {:else if errorOwners}
      <EmptyState
        icon="warning"
        title={$t('filter.ownersLoadFailed')}
        description={$t('filter.facetLoadFailedHelp')}
        padding="12px 0"
      >
        <button class="retry-button" data-testid="owners-retry" on:click={fetchOwners}>
          {$t('filter.retry')}
        </button>
      </EmptyState>
    {:else if allOwners.length === 0}
      <p class="empty-text">{$t('filter.noOwners')}</p>
    {:else}
      <div class="dropdown-section">
        <SearchableMultiSelect
          options={dropdownOwners}
          selectedIds={selectedOwners}
          placeholder={$t('filter.selectOwnersPlaceholder')}
          maxHeight="300px"
          on:select={handleOwnerSelect}
          on:deselect={handleOwnerDeselect}
        />
      </div>
    {/if}
  {/if}
</div>
