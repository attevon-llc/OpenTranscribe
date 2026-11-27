<script context="module" lang="ts">
  export type TagFilterId = 'all' | 'unused' | 'colliding';
</script>

<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import type { TagScope } from '$lib/types/tag';

  export let filter: TagFilterId = 'all';
  /** Rows in the current view; shown on the active tab only, and not at all while null. */
  export let count: number | null = null;
  export let scope: TagScope = 'all';

  const dispatch = createEventDispatcher<{ change: TagFilterId; scopeChange: TagScope }>();

  const SCOPE_SELECT_ID = 'tag-scope-select';
  const FILTER_IDS: readonly TagFilterId[] = ['all', 'unused', 'colliding'];
  const SCOPES: readonly TagScope[] = ['all', 'mine', 'system', 'shared_with_me'];

  $: tabLabels = {
    all: $t('tags.manager.filter.all'),
    unused: $t('tags.manager.filter.unused'),
    colliding: $t('tags.manager.filter.collisions'),
  };
  $: scopeLabels = {
    all: $t('tags.manager.scope.all'),
    mine: $t('tags.manager.scope.mine'),
    system: $t('tags.manager.scope.system'),
    shared_with_me: $t('tags.manager.scope.shared_with_me'),
  };
  $: tabs = FILTER_IDS.map(
    (id): TabItem => ({ id, label: tabLabels[id], badge: id === filter ? count : null })
  );

  function onTabChange(event: CustomEvent<string>) {
    const id = FILTER_IDS.find((candidate) => candidate === event.detail);
    if (id) dispatch('change', id);
  }

  function onScopeChange(event: Event) {
    const value = (event.currentTarget as HTMLSelectElement).value;
    const next = SCOPES.find((candidate) => candidate === value);
    if (next) dispatch('scopeChange', next);
  }
</script>

<div class="tag-filter-bar">
  <div class="filter-tabs">
    <Tabs
      {tabs}
      activeId={filter}
      ariaLabel={$t('tags.manager.filterLabel')}
      on:change={onTabChange}
    />
  </div>
  <div class="scope-picker">
    <label for={SCOPE_SELECT_ID}>{$t('tags.manager.scopeLabel')}</label>
    <select
      id={SCOPE_SELECT_ID}
      class="scope-select"
      value={scope}
      disabled={filter === 'colliding'}
      on:change={onScopeChange}
    >
      {#each SCOPES as option (option)}
        <option value={option}>{scopeLabels[option]}</option>
      {/each}
    </select>
  </div>
</div>

<style>
  .tag-filter-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
  }

  .filter-tabs {
    flex: 1;
    min-width: 0;
    overflow-x: auto;
  }

  .filter-tabs :global(.tab-label) {
    white-space: nowrap;
  }

  .scope-picker {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    gap: var(--space-2);
  }

  .scope-picker label {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    white-space: nowrap;
  }

  /* The global field rule sizes the height; only the width is ours. */
  .scope-select {
    width: auto;
  }

  @media (max-width: 640px) {
    .tag-filter-bar {
      flex-direction: column;
      align-items: stretch;
    }

    .scope-picker {
      align-self: flex-end;
    }
  }
</style>
