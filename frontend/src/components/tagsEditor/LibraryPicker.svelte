<script lang="ts">
  import { t } from '$stores/app/locale';
  import type { TagWithCount } from '$lib/types/tag';
  import SearchableMultiSelect from '$components/ui/SearchableMultiSelect.svelte';

  interface Props {
    /** The few most-used tags worth one click. */
    suggested: TagWithCount[];
    /** Every tag the file does not carry yet, for the searchable list. */
    options: { id: string; name: string; count: number }[];
    busy?: boolean;
    onpick: (uuid: string) => void;
  }

  const { suggested, options, busy = false, onpick }: Props = $props();
</script>

<div class="library">
  <span class="section-label">{$t('tags.suggested')}</span>
  <div class="suggested-list">
    {#each suggested as tag (tag.uuid)}
      <button
        type="button"
        class="suggested-tag"
        title={$t('tags.addExistingTagHint', { tagName: tag.name })}
        disabled={busy}
        onclick={() => onpick(tag.uuid)}
      >
        {tag.name}
      </button>
    {/each}
  </div>
  <span class="section-label">{$t('tags.selectFromAllTags')}</span>
  <SearchableMultiSelect
    {options}
    selectedIds={[]}
    placeholder={$t('tags.addFromLibraryPlaceholder')}
    showCounts
    disabled={busy}
    on:select={(event) => onpick(String(event.detail.id))}
  />
</div>

<style>
  .library {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
  }

  .section-label {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
  }

  .suggested-list {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1-5);
  }

  .suggested-tag {
    padding-block: var(--space-0-5);
    padding-inline: var(--space-2-5);
    border: 1px dashed var(--border-color);
    border-radius: var(--radius-pill);
    background: var(--surface-color);
    color: var(--text-color);
    font-size: var(--font-size-sm);
    box-shadow: none;
  }

  .suggested-tag:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
  }

  .suggested-tag:hover:not(:disabled) {
    border-color: var(--primary-color);
    background: var(--hover-color);
  }
</style>
