<script lang="ts">
  import { t } from '$stores/app/locale';
  import type { Tag } from '$lib/types/tag';

  interface Props {
    tags: Tag[];
    busy?: boolean;
    onremove: (tag: Tag) => void;
  }

  const { tags, busy = false, onremove }: Props = $props();
</script>

{#if tags.length === 0}
  <p class="no-tags">{$t('tags.noTagsYet')}</p>
{:else}
  <div class="tags-list">
    {#each tags as tag (tag.uuid)}
      <span class="tag" class:ai-tag={tag.source === 'auto_ai'}>
        {#if tag.source === 'auto_ai'}
          <span class="ai-icon" title={$t('autoLabel.autoAppliedTag')}>
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="12"
              height="12"
              viewBox="0 0 24 24"
              fill="currentColor"
              aria-hidden="true"
            >
              <path d="M12 2l2.2 7.8L22 12l-7.8 2.2L12 22l-2.2-7.8L2 12l7.8-2.2z" />
            </svg>
          </span>
        {/if}
        <span class="tag-text">{tag.name}</span>
        <button
          type="button"
          class="tag-remove"
          title={$t('tags.removeTag')}
          aria-label={$t('gallery.bulk.tagModal.removeChip', { name: tag.name })}
          disabled={busy}
          onclick={() => onremove(tag)}
        >
          <span aria-hidden="true">×</span>
        </button>
      </span>
    {/each}
  </div>
{/if}

<style>
  .no-tags {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .tags-list {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1-5);
  }

  .tag {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    padding-block: var(--space-0-5);
    padding-inline: var(--space-2-5) var(--space-1);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-pill);
    background: var(--surface-secondary);
    font-size: var(--font-size-sm);
  }

  .tag.ai-tag {
    border-color: rgba(var(--primary-color-rgb), 0.35);
    background: rgba(var(--primary-color-rgb), 0.08);
  }

  /* The light tint washes out on the dark card, so dark gets a stronger one. */
  :global([data-theme='dark']) .tag.ai-tag {
    border-color: rgba(var(--primary-color-rgb), 0.55);
    background: rgba(var(--primary-color-rgb), 0.2);
  }

  .ai-icon {
    display: inline-flex;
    color: var(--primary-on-surface);
  }

  .tag-text {
    overflow-wrap: anywhere;
  }

  .tag-remove {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding-block: 0;
    padding-inline: var(--space-1);
    border: none;
    border-radius: var(--radius-round);
    background: transparent;
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    line-height: var(--line-height-none);
    box-shadow: none;
  }

  .tag-remove:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
  }

  .tag-remove:hover:not(:disabled) {
    background: var(--hover-color);
    color: var(--error-text);
  }
</style>
