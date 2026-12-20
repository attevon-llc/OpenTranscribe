<script lang="ts">
  import './tag-panels.css';
  import { t } from '$stores/locale';
  import type { TagImpact } from '$lib/types/tag';
  import ImpactConfirm from './ImpactConfirm.svelte';
  import { tagOriginKey, type TagListEntry } from './TagList.svelte';

  interface Props {
    /**
     * The selected tags, in the order the tag list shows them. The merge-survivor choices are
     * not taken from that order: they are sorted here by usage (highest first), then by name
     * compared by code point, which is how the server ranks equal usage.
     */
    tags?: TagListEntry[];
    suggestedSurvivorUuid?: string | null;
    busy?: 'merge' | 'delete' | 'promote' | null;
    canPromote?: boolean;
    previewLoading?: boolean;
    mergePreview?: TagImpact | null;
    deletePreview?: TagImpact | null;
    onpreviewmerge?: (survivorUuid: string) => void;
    onconfirmmerge?: (survivorUuid: string) => void;
    oncancelmerge?: () => void;
    onpreviewdelete?: () => void;
    onconfirmdelete?: () => void;
    oncanceldelete?: () => void;
    onpromote?: () => void;
    onclear?: () => void;
  }

  const {
    tags = [],
    suggestedSurvivorUuid = null,
    busy = null,
    canPromote = false,
    previewLoading = false,
    mergePreview = null,
    deletePreview = null,
    onpreviewmerge,
    onconfirmmerge,
    oncancelmerge,
    onpreviewdelete,
    onconfirmdelete,
    oncanceldelete,
    onpromote,
    onclear,
  }: Props = $props();

  const uid = $props.id();
  const groupName = `tag-survivor-${uid}`;

  const locked = $derived(busy !== null);
  const allWritable = $derived(tags.length > 0 && tags.every((tag) => tag.can_write));
  const allPromotable = $derived(
    canPromote && tags.length > 0 && tags.every((tag) => tag.ownership === 'mine')
  );
  const candidates = $derived(
    [...tags].sort(
      (a, b) => b.usage_count - a.usage_count || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)
    )
  );

  // The person's pick survives count and order changes, but a different set of tags starts over.
  const selectionKey = $derived(
    tags
      .map((tag) => tag.uuid)
      .sort()
      .join('|')
  );
  let picked = $state<string | null>(null);
  $effect.pre(() => {
    void selectionKey;
    picked = null;
  });

  const survivorUuid = $derived(
    tags.find((tag) => tag.uuid === picked)?.uuid ??
      tags.find((tag) => tag.uuid === suggestedSurvivorUuid)?.uuid ??
      candidates[0]?.uuid ??
      null
  );
  const survivor = $derived(tags.find((tag) => tag.uuid === survivorUuid) ?? null);
</script>

<div class="tag-panel">
  <header class="tag-panel-header">
    <h2 class="tag-panel-title">{$t('tags.manager.bulk.title', { count: tags.length })}</h2>
    <button
      type="button"
      class="btn btn-secondary btn-sm"
      disabled={locked}
      onclick={() => onclear?.()}
    >
      {$t('tags.manager.action.clearSelection')}
    </button>
  </header>

  {#if allWritable}
    <fieldset class="survivor-picker">
      <legend>{$t('tags.manager.bulk.survivorLegend')}</legend>
      <p class="tag-panel-hint">{$t('tags.manager.bulk.survivorHint')}</p>
      {#each candidates as candidate (candidate.uuid)}
        <label class="survivor-option" class:is-chosen={candidate.uuid === survivorUuid}>
          <input
            type="radio"
            name={groupName}
            value={candidate.uuid}
            checked={candidate.uuid === survivorUuid}
            disabled={locked}
            onchange={() => (picked = candidate.uuid)}
          />
          <span class="option-body">
            <span class="option-name">{candidate.name}</span>
            <span class="option-meta">
              <span>{$t('tags.manager.usage', { count: candidate.usage_count })}</span>
              <span aria-hidden="true">·</span>
              <span>{$t(tagOriginKey(candidate.source))}</span>
            </span>
          </span>
        </label>
      {/each}
    </fieldset>
  {/if}

  <div class="tag-panel-actions">
    {#if allWritable}
      <button
        type="button"
        class="btn btn-primary"
        disabled={locked || tags.length < 2 || !survivorUuid}
        onclick={() => survivorUuid && onpreviewmerge?.(survivorUuid)}
      >
        {$t('tags.manager.action.merge')}
      </button>
    {/if}
    {#if allPromotable}
      <button
        type="button"
        class="btn btn-secondary"
        title={$t('tags.manager.promote.description')}
        disabled={locked}
        onclick={() => onpromote?.()}
      >
        {busy === 'promote'
          ? $t('tags.manager.action.promoting')
          : $t('tags.manager.action.promote')}
      </button>
    {/if}
    {#if allWritable}
      <button
        type="button"
        class="btn tag-danger-outline"
        disabled={locked}
        onclick={() => onpreviewdelete?.()}
      >
        {$t('tags.manager.action.delete')}
      </button>
    {/if}
  </div>

  <ImpactConfirm
    impact={mergePreview}
    loading={previewLoading}
    description={survivor ? $t('tags.manager.bulk.mergeInto', { name: survivor.name }) : undefined}
    confirmLabel={busy === 'merge'
      ? $t('tags.manager.action.merging')
      : $t('tags.manager.action.merge')}
    cancelLabel={$t('tags.manager.action.cancel')}
    confirmDisabled={locked || !survivorUuid}
    cancelDisabled={locked}
    onconfirm={() => survivorUuid && onconfirmmerge?.(survivorUuid)}
    oncancel={() => oncancelmerge?.()}
  />

  <ImpactConfirm
    impact={deletePreview}
    presentation="dialog"
    subject={tags.map((tag) => tag.name).join(', ')}
    confirmLabel={busy === 'delete'
      ? $t('tags.manager.action.deleting')
      : $t('tags.manager.action.delete')}
    cancelLabel={$t('tags.manager.action.cancel')}
    confirmDisabled={locked}
    onconfirm={() => onconfirmdelete?.()}
    oncancel={() => oncanceldelete?.()}
  />
</div>

<style>
  .survivor-picker {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
    margin: 0;
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
  }

  .survivor-picker legend {
    padding-inline: var(--space-1);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-semibold);
  }

  .survivor-option {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2);
    padding: var(--space-2);
    border: 1px solid transparent;
    border-radius: var(--radius-md);
    cursor: pointer;
  }

  .survivor-option:hover {
    background: var(--hover-color);
  }

  .survivor-option.is-chosen {
    border-color: rgba(var(--primary-color-rgb), 0.4);
    background: rgba(var(--primary-color-rgb), 0.08);
  }

  .option-body {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
    min-width: 0;
  }

  .option-name {
    font-weight: var(--font-weight-medium);
    overflow-wrap: anywhere;
  }

  .option-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }
</style>
