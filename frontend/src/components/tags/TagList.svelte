<script context="module" lang="ts">
  import type { Tag, TagCollisionCluster } from '$lib/types/tag';

  export interface TagListEntry extends Tag {
    usage_count: number;
  }

  export type TagSelectMode = 'replace' | 'toggle' | 'range' | 'group' | 'add';

  export interface TagSelectDetail {
    mode: TagSelectMode;
    uuids: string[];
  }

  const ORIGIN_KEYS: Record<string, string> = {
    manual: 'tags.manager.origin.manual',
    auto_ai: 'tags.manager.origin.auto',
    ai_accepted: 'tags.manager.origin.aiAccepted',
  };

  /** The i18n key naming where a tag came from. */
  export function tagOriginKey(source?: string | null): string {
    return (source && ORIGIN_KEYS[source]) || 'tags.manager.origin.unknown';
  }
</script>

<script lang="ts">
  import { createEventDispatcher, tick } from 'svelte';
  import { t } from '$stores/locale';
  import Badge from '$components/ui/Badge.svelte';
  import ExpandableSection from '$components/ui/ExpandableSection.svelte';

  /** One focusable row: a tag, or the header standing for every member of a cluster. */
  interface Row {
    index: number;
    entry: TagListEntry | null;
    isHeader: boolean;
    isSuggestedSurvivor: boolean;
    uuids: string[];
    selected: boolean;
    pending: boolean;
  }

  interface Group {
    key: string;
    cluster: TagCollisionCluster | null;
    rows: Row[];
  }

  export let tags: TagListEntry[] = [];
  /** A non-empty list switches to cluster mode and `tags` is ignored. */
  export let clusters: TagCollisionCluster[] = [];
  export let selectedUuids: string[] = [];
  export let pendingUuids: string[] = [];
  export let label = '';

  const dispatch = createEventDispatcher<{ select: TagSelectDetail }>();

  let focusIndex = 0;
  let anchorIndex: number | null = null;
  const rowElements: HTMLElement[] = [];

  function makeRow(
    index: number,
    entry: TagListEntry | null,
    uuids: string[],
    selection: Set<string>,
    pending: Set<string>,
    isSuggestedSurvivor = false
  ): Row {
    return {
      index,
      entry,
      isHeader: entry === null,
      isSuggestedSurvivor,
      uuids,
      selected: uuids.length > 0 && uuids.every((uuid) => selection.has(uuid)),
      pending: uuids.some((uuid) => pending.has(uuid)),
    };
  }

  // Computed here, not in a function called from the markup: in legacy mode a template call is
  // not tracked, so rows would keep the state they rendered with.
  function buildGroups(
    flat: TagListEntry[],
    grouped: TagCollisionCluster[],
    selected: string[],
    pending: string[]
  ): Group[] {
    const selection = new Set(selected);
    const busy = new Set(pending);
    let next = 0;
    if (grouped.length === 0) {
      const rows = flat.map((entry) =>
        makeRow(next++, entry, [entry.uuid], selection, busy)
      );
      return [{ key: 'all', cluster: null, rows }];
    }
    return grouped.map((cluster) => {
      const rows = [
        makeRow(next++, null, cluster.members.map((member) => member.uuid), selection, busy),
        ...cluster.members.map((member) =>
          makeRow(next++, member, [member.uuid], selection, busy, member.suggested_survivor)
        ),
      ];
      return { key: cluster.normalized_name, cluster, rows };
    });
  }

  $: groups = buildGroups(tags, clusters, selectedUuids, pendingUuids);
  $: rows = groups.flatMap((group) => group.rows);
  $: if (focusIndex > rows.length - 1) focusIndex = Math.max(rows.length - 1, 0);
  $: announcement =
    selectedUuids.length === 0
      ? $t('tags.manager.selectionNone')
      : $t('tags.manager.selectionCount', { count: selectedUuids.length });

  function emit(mode: TagSelectMode, uuids: string[]) {
    if (uuids.length > 0) dispatch('select', { mode, uuids });
  }

  function emitRange(from: number, to: number) {
    const [low, high] = from <= to ? [from, to] : [to, from];
    const uuids = rows.slice(low, high + 1).flatMap((row) => row.uuids);
    emit('range', Array.from(new Set(uuids)));
  }

  function activate(row: Row, additive: boolean) {
    anchorIndex = row.index;
    focusIndex = row.index;
    emit(row.isHeader ? 'group' : additive ? 'toggle' : 'replace', row.uuids);
  }

  function onClick(event: MouseEvent, row: Row) {
    if (row.pending) return;
    focusIndex = row.index;
    if (event.shiftKey) {
      emitRange(anchorIndex ?? row.index, row.index);
      return;
    }
    activate(row, event.ctrlKey || event.metaKey);
  }

  function addSuggestion(uuid: string) {
    if (!pendingUuids.includes(uuid)) emit('add', [uuid]);
  }

  function moveTarget(key: string, from: number): number | null {
    const last = rows.length - 1;
    switch (key) {
      case 'ArrowDown':
        return Math.min(from + 1, last);
      case 'ArrowUp':
        return Math.max(from - 1, 0);
      case 'Home':
        return 0;
      case 'End':
        return last;
      default:
        return null;
    }
  }

  async function moveFocus(event: KeyboardEvent, row: Row, target: number) {
    focusIndex = target;
    if (event.shiftKey) {
      anchorIndex ??= row.index;
      if (!rows[target]?.pending) emitRange(anchorIndex, target);
    }
    await tick();
    rowElements[target]?.focus();
  }

  function onKeydown(event: KeyboardEvent, row: Row) {
    const target = moveTarget(event.key, row.index);
    if (target !== null) {
      event.preventDefault();
      void moveFocus(event, row, target);
    } else if (event.key === ' ' || event.key === 'Enter') {
      event.preventDefault();
      if (!row.pending) activate(row, event.key === ' ');
    }
  }
</script>

{#snippet ownershipBadge(entry: TagListEntry)}
  {#if entry.ownership === 'system'}
    <Badge variant="info" title={$t('tags.manager.sharedTooltip')}>
      {$t('tags.manager.sharedBadge')}
    </Badge>
  {:else if entry.ownership === 'shared_with_me'}
    <Badge variant="default" title={$t('tags.manager.sharedWithMeTooltip')}>
      {$t('tags.manager.sharedWithMeBadge')}
    </Badge>
  {/if}
{/snippet}

{#snippet metaLine(first: string, second: string)}
  <span class="tag-meta">
    <span>{first}</span>
    <span aria-hidden="true">·</span>
    <span>{second}</span>
  </span>
{/snippet}

{#snippet listbox(group: Group)}
  <div class="listbox" role="listbox" aria-multiselectable="true" aria-label={group.cluster?.normalized_name ?? label}>
    {#each group.rows as row (row.isHeader ? `header:${group.key}` : row.entry?.uuid)}
      <div
        class="row"
        class:cluster-header={row.isHeader}
        class:cluster-member={group.cluster !== null && !row.isHeader}
        class:is-selected={row.selected}
        class:is-pending={row.pending}
        role="option"
        tabindex={row.index === focusIndex ? 0 : -1}
        aria-selected={row.selected ? 'true' : 'false'}
        aria-disabled={row.pending ? 'true' : 'false'}
        bind:this={rowElements[row.index]}
        on:click={(event) => onClick(event, row)}
        on:keydown={(event) => onKeydown(event, row)}
      >
        {#if row.entry}
          <span class="row-head">
            <span class="row-name">{row.entry.name}</span>
            {#if row.isSuggestedSurvivor}
              <Badge variant="info">{$t('tags.manager.cluster.suggested')}</Badge>
            {/if}
            {@render ownershipBadge(row.entry)}
          </span>
          {@render metaLine(
            $t('tags.manager.usage', { count: row.entry.usage_count }),
            $t(tagOriginKey(row.entry.source))
          )}
        {:else}
          <span class="row-name">{group.cluster?.normalized_name}</span>
          {@render metaLine(
            $t('tags.manager.cluster.memberCount', { count: row.uuids.length }),
            $t('tags.manager.cluster.select')
          )}
        {/if}
      </div>
    {/each}
  </div>
{/snippet}

<div class="tag-list">
  {#each groups as group (group.key)}
    {#if group.cluster}
      <section class="cluster">
        {@render listbox(group)}
        {#if group.cluster.suggestions.length > 0}
          <div class="suggestions">
            <ExpandableSection
              title={$t('tags.manager.cluster.alsoSimilar', {
                count: group.cluster.suggestions.length,
              })}
            >
              <ul class="suggestion-list">
                {#each group.cluster.suggestions as suggestion (suggestion.uuid)}
                  <li>
                    <button
                      type="button"
                      class="suggestion"
                      disabled={pendingUuids.includes(suggestion.uuid)}
                      on:click={() => addSuggestion(suggestion.uuid)}
                    >
                      <span class="row-head">
                        <span class="row-name">{suggestion.name}</span>
                        <span class="similarity">
                          {$t('tags.manager.cluster.similarity', {
                            percent: Math.round(suggestion.similarity * 100),
                          })}
                        </span>
                      </span>
                      {@render metaLine(
                        $t('tags.manager.usage', { count: suggestion.usage_count }),
                        $t(tagOriginKey(suggestion.source))
                      )}
                      <span class="suggestion-action">
                        {$t('tags.manager.cluster.addSuggestion', { name: suggestion.name })}
                      </span>
                    </button>
                  </li>
                {/each}
              </ul>
            </ExpandableSection>
          </div>
        {/if}
      </section>
    {:else}
      {@render listbox(group)}
    {/if}
  {/each}
  <div class="sr-only" role="status" aria-live="polite">{announcement}</div>
</div>

<style>
  .tag-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .listbox {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
  }

  .cluster {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    padding-block-end: var(--space-2);
    border-block-end: 1px solid var(--border-color);
  }

  .row {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
    padding-block: var(--space-2);
    padding-inline: var(--space-3);
    border: 1px solid transparent;
    border-radius: var(--radius-md);
    color: var(--text-color);
    cursor: pointer;
    user-select: none;
    transition: background-color var(--duration-fast);
  }

  .row:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
  }

  .row:hover {
    background: var(--hover-color);
  }

  .row.is-selected {
    background: rgba(var(--primary-color-rgb), 0.12);
    border-color: rgba(var(--primary-color-rgb), 0.4);
  }

  .row.is-pending {
    opacity: 0.5;
    pointer-events: none;
  }

  .row-name {
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    overflow-wrap: anywhere;
  }

  .cluster-header {
    background: var(--surface-secondary);
  }

  .cluster-header .row-name {
    font-weight: var(--font-weight-semibold);
  }

  .cluster-member,
  .suggestions {
    margin-inline-start: var(--space-6);
  }

  .row-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1-5);
    min-width: 0;
  }

  .tag-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .suggestion-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .suggestion {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--space-0-5);
    width: 100%;
    padding-block: var(--space-2);
    padding-inline: var(--space-3);
    border: 1px dashed var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
    color: var(--text-color);
    text-align: start;
    box-shadow: none;
  }

  .suggestion:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
  }

  .similarity {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .suggestion-action {
    font-size: var(--font-size-xs);
    color: var(--primary-on-surface);
  }

  @media (max-width: 768px) {
    .cluster-member,
    .suggestions {
      margin-inline-start: var(--space-3);
    }
  }
</style>
