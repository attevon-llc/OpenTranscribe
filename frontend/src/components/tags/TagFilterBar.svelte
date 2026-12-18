<script module lang="ts">
  export type TagFilterId = 'all' | 'unused' | 'colliding';
</script>

<script lang="ts">
  import { t } from '$stores/app/locale';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import type { TagScope } from '$lib/types/tag';

  interface Props {
    filter?: TagFilterId;
    /** Rows in the current view; shown on the active tab only, and not at all while null. */
    count?: number | null;
    scope?: TagScope;
    onchange?: (filter: TagFilterId) => void;
    onscopechange?: (scope: TagScope) => void;
  }

  const { filter = 'all', count = null, scope = 'all', onchange, onscopechange }: Props = $props();

  const SCOPE_SELECT_ID = 'tag-scope-select';
  const FILTER_LABELS: Record<TagFilterId, string> = {
    all: 'tags.manager.filter.all',
    unused: 'tags.manager.filter.unused',
    colliding: 'tags.manager.filter.collisions',
  };
  const SCOPE_LABELS: Record<TagScope, string> = {
    all: 'tags.manager.scope.all',
    mine: 'tags.manager.scope.mine',
    system: 'tags.manager.scope.system',
    shared_with_me: 'tags.manager.scope.shared_with_me',
  };
  const filterIds = Object.keys(FILTER_LABELS) as TagFilterId[];
  const scopes = Object.keys(SCOPE_LABELS) as TagScope[];

  const tabs = $derived(
    filterIds.map(
      (id): TabItem => ({ id, label: $t(FILTER_LABELS[id]), badge: id === filter ? count : null })
    )
  );

  function pick<V extends string>(options: readonly V[], value: string): V | undefined {
    return options.find((option) => option === value);
  }
</script>

<div class="tag-filter-bar">
  <div class="filter-tabs">
    <Tabs
      {tabs}
      activeId={filter}
      ariaLabel={$t('tags.manager.filterLabel')}
      on:change={(event) => {
        const next = pick(filterIds, event.detail);
        if (next) onchange?.(next);
      }}
    />
  </div>
  <div class="scope-picker">
    <label for={SCOPE_SELECT_ID}>{$t('tags.manager.scopeLabel')}</label>
    <select
      id={SCOPE_SELECT_ID}
      class="scope-select"
      value={scope}
      disabled={filter === 'colliding'}
      onchange={(event) => {
        const next = pick(scopes, event.currentTarget.value);
        if (next) onscopechange?.(next);
      }}
    >
      {#each scopes as option (option)}
        <option value={option}>{$t(SCOPE_LABELS[option])}</option>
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
