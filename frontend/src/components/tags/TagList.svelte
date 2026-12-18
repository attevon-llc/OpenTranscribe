<script module lang="ts">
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
  import { tick } from 'svelte';
  import { t } from '$stores/app/locale';
  import Badge from '$components/ui/Badge.svelte';
  import ExpandableSection from '$components/ui/ExpandableSection.svelte';

  /** One focusable row: a tag, or the header standing for every member of a cluster. */
  interface Row {
    index: number;
    entry: TagListEntry | null;
    uuids: string[];
    suggestedSurvivor: boolean;
    selected: boolean;
    pending: boolean;
  }

  interface Group {
    key: string;
    cluster: TagCollisionCluster | null;
    rows: Row[];
  }

  interface Props {
    tags?: TagListEntry[];
    /** A non-empty list switches to cluster mode and `tags` is ignored. */
    clusters?: TagCollisionCluster[];
    selectedUuids?: string[];
    pendingUuids?: string[];
    label?: string;
    onselect?: (detail: TagSelectDetail) => void;
  }

  const {
    tags = [],
    clusters = [],
    selectedUuids = [],
    pendingUuids = [],
    label = '',
    onselect,
  }: Props = $props();

  let focusIndex = $state(0);
  let anchorIndex = $state<number | null>(null);
  const rowElements: HTMLElement[] = [];

  const groups = $derived.by((): Group[] => {
    const chosen = new Set(selectedUuids);
    const inFlight = new Set(pendingUuids);
    let position = 0;
    const rowOf = (
      entry: TagListEntry | null,
      uuids: string[],
      suggestedSurvivor = false
    ): Row => ({
      index: position++,
      entry,
      uuids,
      suggestedSurvivor,
      selected: uuids.length > 0 && uuids.every((uuid) => chosen.has(uuid)),
      pending: uuids.some((uuid) => inFlight.has(uuid)),
    });

    if (clusters.length === 0) {
      return [{ key: 'all', cluster: null, rows: tags.map((tag) => rowOf(tag, [tag.uuid])) }];
    }
    return clusters.map((cluster) => ({
      key: cluster.normalized_name,
      cluster,
      rows: [
        rowOf(
          null,
          cluster.members.map((member) => member.uuid)
        ),
        ...cluster.members.map((member) => rowOf(member, [member.uuid], member.suggested_survivor)),
      ],
    }));
  });
  const rows = $derived(groups.flatMap((group) => group.rows));
  // The row count can shrink under the cursor (a filter, a reload): keep the tab stop on a real row.
  const tabStop = $derived(Math.min(focusIndex, Math.max(rows.length - 1, 0)));
  const announcement = $derived(
    selectedUuids.length === 0
      ? $t('tags.manager.selectionNone')
      : $t('tags.manager.selectionCount', { count: selectedUuids.length })
  );

  function select(mode: TagSelectMode, uuids: string[]) {
    if (uuids.length > 0) onselect?.({ mode, uuids });
  }

  function selectRange(from: number, to: number) {
    const span = rows.slice(Math.min(from, to), Math.max(from, to) + 1);
    select('range', [...new Set(span.flatMap((row) => row.uuids))]);
  }

  function activate(row: Row, additive: boolean) {
    anchorIndex = focusIndex = row.index;
    select(row.entry === null ? 'group' : additive ? 'toggle' : 'replace', row.uuids);
  }

  function click(event: MouseEvent, row: Row) {
    if (row.pending) return;
    focusIndex = row.index;
    if (event.shiftKey) selectRange(anchorIndex ?? row.index, row.index);
    else activate(row, event.ctrlKey || event.metaKey);
  }

  function addSuggestion(uuid: string) {
    if (!pendingUuids.includes(uuid)) select('add', [uuid]);
  }

  /** Where an arrow, Home or End key sends focus from `from`, or null for any other key. */
  function destination(key: string, from: number): number | null {
    const last = rows.length - 1;
    if (key === 'ArrowDown') return Math.min(from + 1, last);
    if (key === 'ArrowUp') return Math.max(from - 1, 0);
    if (key === 'Home') return 0;
    if (key === 'End') return last;
    return null;
  }

  async function moveFocus(event: KeyboardEvent, row: Row, target: number) {
    focusIndex = target;
    if (event.shiftKey) {
      anchorIndex ??= row.index;
      if (!rows[target]?.pending) selectRange(anchorIndex, target);
    }
    await tick();
    rowElements[target]?.focus();
  }

  function keydown(event: KeyboardEvent, row: Row) {
    const target = destination(event.key, row.index);
    if (target !== null) {
      event.preventDefault();
      void moveFocus(event, row, target);
      return;
    }
    if (event.key !== ' ' && event.key !== 'Enter') return;
    event.preventDefault();
    if (!row.pending) activate(row, event.key === ' ');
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
  <div
    class="listbox"
    role="listbox"
    aria-multiselectable="true"
    aria-label={group.cluster?.normalized_name ?? label}
  >
    {#each group.rows as row (row.entry ? row.entry.uuid : `header:${group.key}`)}
      <div
        class="row"
        class:cluster-header={row.entry === null}
        class:cluster-member={group.cluster !== null && row.entry !== null}
        class:is-selected={row.selected}
        class:is-pending={row.pending}
        role="option"
        tabindex={row.index === tabStop ? 0 : -1}
        aria-selected={row.selected ? 'true' : 'false'}
        aria-disabled={row.pending ? 'true' : 'false'}
        bind:this={rowElements[row.index]}
        onclick={(event) => click(event, row)}
        onkeydown={(event) => keydown(event, row)}
      >
        {#if row.entry}
          <span class="row-head">
            <span class="row-name">{row.entry.name}</span>
            {#if row.suggestedSurvivor}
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
                      onclick={() => addSuggestion(suggestion.uuid)}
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
