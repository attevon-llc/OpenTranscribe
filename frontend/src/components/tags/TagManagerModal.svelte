<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import { t } from '$stores/app/locale';
  import { user } from '$stores/auth/auth';
  import { capabilities } from '$stores/app/capabilities';
  import { clampTagNameInput } from '$lib/utils/tagName';
  import { canWriteSystemTags } from '$lib/types/tag';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import ListRowSkeleton from '$components/ui/ListRowSkeleton.svelte';
  import TagBulkSummary from './TagBulkSummary.svelte';
  import TagDetailPanel from './TagDetailPanel.svelte';
  import TagFilterBar from './TagFilterBar.svelte';
  import TagList from './TagList.svelte';
  import TagShareModal from './TagShareModal.svelte';
  import { TagManagerState } from './tagManagerState.svelte';

  const manager = new TagManagerState((key, params) => $t(key, params));

  const canPromote = $derived(canWriteSystemTags($user?.role, $capabilities.tenancyMode));
  const emptyCopy = $derived(
    {
      all: { title: 'tags.manager.empty.allTitle', body: 'tags.manager.empty.allDescription' },
      unused: {
        title: 'tags.manager.empty.unusedTitle',
        body: 'tags.manager.empty.unusedDescription',
      },
      colliding: {
        title: 'tags.manager.empty.collisionsTitle',
        body: 'tags.manager.empty.collisionsDescription',
      },
    }[manager.filter]
  );

  onMount(() => {
    void manager.load();
  });

  // A new selection, or a reload that rebuilt the rows, refetches the files the panel lists.
  $effect(() => {
    const entry = manager.single;
    untrack(() => void manager.loadFilesFor(entry));
  });

  function submitOnEnter(event: KeyboardEvent) {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    void manager.create();
  }
</script>

<div class="tags-manager" class:has-selection={manager.selected.length > 0}>
  <div class="create-row">
    <div class="field-with-icon">
      <svg
        class="field-icon"
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <line x1="12" y1="5" x2="12" y2="19" />
        <line x1="5" y1="12" x2="19" y2="12" />
      </svg>
      <label class="sr-only" for="tags-manager-create">{$t('tags.manager.create.label')}</label>
      <input
        id="tags-manager-create"
        type="text"
        value={manager.createText}
        placeholder={$t('tags.manager.create.placeholder')}
        title={$t('tags.manager.create.tooltip')}
        disabled={manager.creating}
        oninput={(event) => (manager.createText = clampTagNameInput(event))}
        onkeydown={submitOnEnter}
      />
    </div>
    <button
      type="button"
      class="btn btn-primary"
      title={$t('tags.manager.create.tooltip')}
      disabled={manager.creating || manager.createText.trim() === ''}
      onclick={() => manager.create()}
    >
      {manager.creating ? $t('tags.manager.create.creating') : $t('tags.manager.create.submit')}
    </button>
  </div>

  {#if manager.showControls}
    <div class="list-controls">
      <div class="field-with-icon">
        <svg
          class="field-icon"
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <circle cx="11" cy="11" r="7" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
        </svg>
        <input
          type="search"
          class="search-input"
          bind:value={manager.search}
          placeholder={$t('tags.manager.searchPlaceholder')}
          aria-label={$t('tags.manager.searchLabel')}
        />
        {#if manager.search !== ''}
          <button
            type="button"
            class="clear-search"
            title={$t('tags.manager.clearSearch')}
            aria-label={$t('tags.manager.clearSearch')}
            onclick={() => (manager.search = '')}
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <line x1="18" y1="6" x2="6" y2="18" />
              <line x1="6" y1="6" x2="18" y2="18" />
            </svg>
          </button>
        {/if}
      </div>
      <label class="sort-label">
        <span>{$t('tags.manager.sortLabel')}</span>
        <select
          class="sort-select"
          value={manager.sort}
          onchange={(event) => (manager.sort = event.currentTarget.value === 'name' ? 'name' : 'usage')}
        >
          <option value="usage">{$t('tags.manager.sort.usage')}</option>
          <option value="name">{$t('tags.manager.sort.name')}</option>
        </select>
      </label>
    </div>
  {/if}

  <TagFilterBar
    filter={manager.filter}
    count={manager.count}
    scope={manager.scope}
    onchange={(filter) => manager.setFilter(filter)}
    onscopechange={(scope) => manager.setScope(scope)}
  />

  <div class="panes">
    <div class="list-pane">
      {#if manager.loading}
        <ListRowSkeleton count={6} size="compact" />
      {:else if manager.loadError}
        <div class="load-error" role="alert">
          <p>{manager.loadError}</p>
          <button type="button" class="btn btn-secondary" onclick={() => manager.load()}>
            {$t('tags.manager.retry')}
          </button>
        </div>
      {:else if manager.libraryEmpty}
        <EmptyState
          icon="tag"
          title={$t(emptyCopy.title)}
          description={$t(emptyCopy.body)}
        />
      {:else if manager.noMatch}
        <EmptyState title={$t('tags.manager.empty.noMatchTitle', { query: manager.search.trim() })}>
          <svg
            slot="icon"
            xmlns="http://www.w3.org/2000/svg"
            width="40"
            height="40"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <circle cx="11" cy="11" r="7" />
            <line x1="21" y1="21" x2="16.65" y2="16.65" />
          </svg>
        </EmptyState>
      {:else}
        <TagList
          tags={manager.visible}
          clusters={manager.clusters}
          selectedUuids={manager.selected}
          pendingUuids={manager.pending}
          label={$t('tags.manager.listLabel')}
          onselect={(detail) => manager.select(detail)}
        />
      {/if}
    </div>

    <div class="detail-pane">
      {#if manager.selected.length > 0}
        <button
          type="button"
          class="btn btn-secondary btn-sm back-button"
          onclick={() => manager.clearSelection()}
        >
          {$t('tags.manager.back')}
        </button>
      {/if}
      {#if manager.single}
        <TagDetailPanel
          tag={manager.single}
          busy={manager.busy === 'merge' ? null : manager.busy}
          {canPromote}
          files={manager.files}
          fileTotal={manager.fileTotal}
          filesLoading={manager.filesLoading}
          previewLoading={manager.previewLoading}
          deletePreview={manager.deletePreview}
          renameMergeImpact={manager.renameMergeImpact}
          onrename={(name) => manager.renameSingle(name, false)}
          onconfirmrenamemerge={(name) => manager.renameSingle(name, true)}
          oncancelrenamemerge={() => (manager.renameMergeImpact = null)}
          onpreviewdelete={() => manager.previewDelete()}
          onconfirmdelete={() => manager.removeSelected()}
          oncanceldelete={() => (manager.deletePreview = null)}
          onpromote={() => manager.promoteSelected()}
          onshare={() => manager.openShare()}
        />
      {:else if manager.selectedEntries.length > 1}
        <TagBulkSummary
          tags={manager.selectedEntries}
          suggestedSurvivorUuid={manager.survivorHint}
          busy={manager.busy === 'rename' ? null : manager.busy}
          {canPromote}
          previewLoading={manager.previewLoading}
          mergePreview={manager.mergePreview}
          deletePreview={manager.deletePreview}
          onpreviewmerge={(survivor) => manager.previewMerge(survivor)}
          onconfirmmerge={(survivor) => manager.mergeInto(survivor)}
          oncancelmerge={() => (manager.mergePreview = null)}
          onpreviewdelete={() => manager.previewDelete()}
          onconfirmdelete={() => manager.removeSelected()}
          oncanceldelete={() => (manager.deletePreview = null)}
          onpromote={() => manager.promoteSelected()}
          onclear={() => manager.clearSelection()}
        />
      {:else}
        <div class="select-prompt">
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="32"
            height="32"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path
              d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"
            />
            <line x1="7" y1="7" x2="7.01" y2="7" />
          </svg>
          <p>{$t('tags.manager.selectPrompt')}</p>
        </div>
      {/if}
    </div>
  </div>
</div>

{#if manager.shareTarget}
  <TagShareModal
    tagUuid={manager.shareTarget.uuid}
    tagName={manager.shareTarget.name}
    onclose={() => (manager.shareTarget = null)}
    onchanged={() => manager.load()}
  />
{/if}

<style>
  .tags-manager {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    min-height: 0;
    color: var(--text-color);
  }

  .create-row,
  .list-controls {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .field-with-icon {
    position: relative;
    flex: 1;
    min-width: 0;
  }

  .field-with-icon input {
    width: 100%;
    padding-inline: var(--space-8);
  }

  .field-icon {
    position: absolute;
    inset-block-start: 50%;
    inset-inline-start: var(--space-2-5);
    transform: translateY(-50%);
    color: var(--text-secondary);
    pointer-events: none;
  }

  .clear-search {
    position: absolute;
    inset-block-start: 50%;
    inset-inline-end: var(--space-1-5);
    transform: translateY(-50%);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    padding: var(--space-1);
    border: none;
    border-radius: var(--radius-sm);
    background: transparent;
    color: var(--text-secondary);
    box-shadow: none;
  }

  .clear-search:hover {
    background: var(--hover-color);
    color: var(--text-color);
  }

  .sort-label {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    white-space: nowrap;
  }

  .sort-select {
    width: auto;
  }

  .panes {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr);
    gap: var(--space-4);
    align-items: start;
    min-height: 0;
  }

  .list-pane,
  .detail-pane {
    max-height: 60vh;
    overflow-y: auto;
  }

  .list-pane {
    padding-inline-end: var(--space-1);
  }

  .detail-pane {
    position: sticky;
    inset-block-start: 0;
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-color);
  }

  .back-button {
    display: none;
    margin-block-end: var(--space-3);
  }

  .select-prompt {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--space-2);
    padding-block: var(--space-8);
    color: var(--text-secondary);
    text-align: center;
  }

  .select-prompt p {
    margin: 0;
  }

  .load-error {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--space-2);
    padding: var(--space-3);
    border: 1px solid var(--error-border);
    border-radius: var(--radius-lg);
    background: var(--error-bg);
    color: var(--error-text);
  }

  .load-error p {
    margin: 0;
  }

  @media (max-width: 768px) {
    .panes {
      grid-template-columns: minmax(0, 1fr);
    }

    .detail-pane {
      position: static;
    }

    .has-selection .list-pane,
    .tags-manager:not(.has-selection) .detail-pane {
      display: none;
    }

    .back-button {
      display: inline-flex;
    }
  }

  @media (max-width: 640px) {
    .create-row,
    .list-controls {
      flex-wrap: wrap;
    }

    .field-with-icon {
      flex-basis: 100%;
    }
  }
</style>
