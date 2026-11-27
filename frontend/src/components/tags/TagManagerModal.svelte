<script lang="ts">
  import { onMount } from 'svelte';
  import { t } from '$stores/locale';
  import { user } from '$stores/auth';
  import { capabilities } from '$stores/capabilities';
  import { toastStore } from '$stores/toast';
  import {
    createTag,
    deleteTags,
    getTagImpact,
    listFilesForTag,
    listTagCollisions,
    listTags,
    mergeTags,
    promoteTags,
    renameTag,
  } from '$lib/api/tags';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { clampTagNameInput } from '$lib/utils/tagName';
  import {
    canWriteSystemTags,
    type TagCollisionCluster,
    type TaggedFile,
    type TagImpact,
    type TagMutationResult,
    type TagScope,
  } from '$lib/types/tag';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import ListRowSkeleton from '$components/ui/ListRowSkeleton.svelte';
  import TagBulkSummary from './TagBulkSummary.svelte';
  import TagDetailPanel from './TagDetailPanel.svelte';
  import TagFilterBar, { type TagFilterId } from './TagFilterBar.svelte';
  import TagList, { type TagListEntry, type TagSelectDetail } from './TagList.svelte';
  import TagShareModal from './TagShareModal.svelte';
  import {
    buildEntryIndex,
    reduceSelection,
    suggestedSurvivor,
    visibleTags,
    type TagSort,
  } from './tagManagerModel';

  type BusyKind = 'rename' | 'delete' | 'promote' | 'merge';

  let filter: TagFilterId = 'all';
  let scope: TagScope = 'all';
  let loading = true;
  let loadError = '';
  let flat: TagListEntry[] = [];
  let clusters: TagCollisionCluster[] = [];
  let search = '';
  let sort: TagSort = 'usage';
  let createText = '';
  let creating = false;
  let selected: string[] = [];
  let previewLoading = false;
  let deletePreview: TagImpact | null = null;
  let mergePreview: TagImpact | null = null;
  let renameMergeImpact: TagImpact | null = null;
  let busy: BusyKind | null = null;
  let pending: string[] = [];
  let files: TaggedFile[] = [];
  let fileTotal = 0;
  let filesLoading = false;
  let shareTarget: { uuid: string; name: string } | null = null;

  // Each counter lets a slower, older response notice it has been superseded and drop itself.
  let loadRequest = 0;
  let previewRequest = 0;
  let filesRequest = 0;

  $: index = buildEntryIndex(flat, clusters);
  $: selectedEntries = index.filter((entry) => selected.includes(entry.uuid));
  $: selectedUuids = selectedEntries.map((entry) => entry.uuid);
  $: single = selectedEntries.length === 1 ? (selectedEntries[0] ?? null) : null;
  $: visible = visibleTags(flat, search, sort);
  $: clustering = clusters.length > 0;
  $: settled = !loading && loadError === '';
  $: showControls = settled && filter !== 'colliding';
  $: libraryEmpty = settled && !clustering && flat.length === 0;
  $: noMatch = settled && !clustering && flat.length > 0 && visible.length === 0;
  $: count = !settled ? null : clustering ? clusters.length : visible.length;
  $: survivorHint = suggestedSurvivor(clusters, selected);
  $: canPromote = canWriteSystemTags($user?.role, $capabilities.tenancyMode);
  $: void loadFiles(single);

  onMount(() => {
    void load();
  });

  async function load() {
    const request = ++loadRequest;
    loading = true;
    loadError = '';
    try {
      if (filter === 'colliding') {
        const found = await listTagCollisions();
        if (request !== loadRequest) return;
        clusters = found;
        flat = [];
      } else {
        const found = await listTags({ unused: filter === 'unused' ? true : undefined, scope });
        if (request !== loadRequest) return;
        flat = found;
        clusters = [];
      }
    } catch (err) {
      if (request !== loadRequest) return;
      flat = [];
      clusters = [];
      loadError = getErrorMessage(err, $t('tags.manager.loadFailed'));
    } finally {
      if (request === loadRequest) loading = false;
    }
  }

  async function loadFiles(entry: TagListEntry | null) {
    const request = ++filesRequest;
    files = [];
    fileTotal = 0;
    filesLoading = entry !== null;
    if (!entry) return;
    try {
      const found = await listFilesForTag(entry.uuid);
      if (request === filesRequest) {
        files = found.files;
        fileTotal = found.total;
      }
    } catch {
      // The panel says there are no files; a failed side lookup is not worth a toast.
    } finally {
      if (request === filesRequest) filesLoading = false;
    }
  }

  function dropPreviews() {
    previewRequest += 1;
    previewLoading = false;
    deletePreview = null;
    mergePreview = null;
    renameMergeImpact = null;
  }

  function resetView() {
    selected = [];
    dropPreviews();
    void load();
  }

  function changeFilter(event: CustomEvent<TagFilterId>) {
    filter = event.detail;
    resetView();
  }

  function changeScope(event: CustomEvent<TagScope>) {
    scope = event.detail;
    resetView();
  }

  function select(event: CustomEvent<TagSelectDetail>) {
    selected = reduceSelection(selected, event.detail);
    dropPreviews();
  }

  function clearSelection() {
    selected = [];
    dropPreviews();
  }

  async function preview(uuids: string[], show: (impact: TagImpact) => void) {
    if (uuids.length === 0) return;
    dropPreviews();
    const request = previewRequest;
    previewLoading = true;
    try {
      const impact = await getTagImpact(uuids);
      if (request === previewRequest) show(impact);
    } catch (err) {
      if (request === previewRequest) {
        toastStore.error(getErrorMessage(err, $t('tags.manager.toast.previewFailed')));
      }
    } finally {
      if (request === previewRequest) previewLoading = false;
    }
  }

  const previewDelete = () => preview(selectedUuids, (impact) => (deletePreview = impact));

  function previewMerge(survivor: string) {
    return preview(
      selectedUuids.filter((uuid) => uuid !== survivor),
      (impact) => (mergePreview = impact)
    );
  }

  /** Runs one mutation at a time. `describe` returns the success toast, or null if nothing applied. */
  async function mutate(
    kind: BusyKind,
    affected: string[],
    action: () => Promise<TagMutationResult>,
    describe: (result: TagMutationResult) => string | null
  ) {
    if (busy !== null) return;
    busy = kind;
    pending = affected;
    try {
      const message = describe(await action());
      if (message === null) return;
      toastStore.success(message);
      selected = [];
      dropPreviews();
      void load();
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('tags.manager.toast.actionFailed')));
    } finally {
      busy = null;
      pending = [];
    }
  }

  const removeSelected = () =>
    mutate(
      'delete',
      selectedUuids,
      () => deleteTags(selectedUuids),
      () => $t('tags.manager.toast.deleted')
    );

  const promoteSelected = () =>
    mutate(
      'promote',
      selectedUuids,
      () => promoteTags(selectedUuids),
      () => $t('tags.manager.promote.done')
    );

  function mergeInto(survivor: string) {
    const sources = selectedUuids.filter((uuid) => uuid !== survivor);
    if (sources.length === 0) return Promise.resolve();
    return mutate(
      'merge',
      selectedUuids,
      () => mergeTags(survivor, sources),
      () => $t('tags.manager.toast.merged')
    );
  }

  function renameSingle(name: string, confirmMerge: boolean) {
    const target = single;
    if (!target) return Promise.resolve();
    return mutate(
      'rename',
      [target.uuid],
      () => renameTag(target.uuid, { name, confirm_merge: confirmMerge }),
      (result) => {
        if (result.requires_confirmation) {
          renameMergeImpact = result.impact;
          return null;
        }
        renameMergeImpact = null;
        return result.merged ? $t('tags.manager.toast.merged') : $t('tags.manager.toast.renamed');
      }
    );
  }

  /** Uuids the user could already see, so a create that lands on one reads as "found". */
  async function knownUuids(): Promise<string[]> {
    const fromView = buildEntryIndex(flat, clusters).map((entry) => entry.uuid);
    if (filter === 'all' && scope === 'all') return fromView;
    try {
      return (await listTags()).map((tag) => tag.uuid);
    } catch {
      return fromView;
    }
  }

  async function create() {
    const name = createText.trim();
    if (name === '' || creating) return;
    creating = true;
    try {
      const known = await knownUuids();
      const created = await createTag(name);
      const existing = known.includes(created.uuid) || created.name !== name;
      toastStore.success(
        existing
          ? $t('tags.manager.create.resolved', { name: created.name })
          : $t('tags.manager.create.created', { name: created.name })
      );
      createText = '';
      await load();
      if (buildEntryIndex(flat, clusters).some((entry) => entry.uuid === created.uuid)) {
        selected = [created.uuid];
        dropPreviews();
      }
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('tags.manager.create.failed')));
    } finally {
      creating = false;
    }
  }

  function onCreateKeydown(event: KeyboardEvent) {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    void create();
  }

  function shareSingle() {
    if (single) shareTarget = { uuid: single.uuid, name: single.name };
  }

  $: emptyCopy = {
    all: [$t('tags.manager.empty.allTitle'), $t('tags.manager.empty.allDescription')],
    unused: [$t('tags.manager.empty.unusedTitle'), $t('tags.manager.empty.unusedDescription')],
    colliding: [
      $t('tags.manager.empty.collisionsTitle'),
      $t('tags.manager.empty.collisionsDescription'),
    ],
  }[filter];
</script>

<div class="tags-manager" class:has-selection={selected.length > 0}>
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
        value={createText}
        placeholder={$t('tags.manager.create.placeholder')}
        title={$t('tags.manager.create.tooltip')}
        disabled={creating}
        on:input={(event) => (createText = clampTagNameInput(event))}
        on:keydown={onCreateKeydown}
      />
    </div>
    <button
      type="button"
      class="btn btn-primary"
      title={$t('tags.manager.create.tooltip')}
      disabled={creating || createText.trim() === ''}
      on:click={create}
    >
      {creating ? $t('tags.manager.create.creating') : $t('tags.manager.create.submit')}
    </button>
  </div>

  {#if showControls}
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
          bind:value={search}
          placeholder={$t('tags.manager.searchPlaceholder')}
          aria-label={$t('tags.manager.searchLabel')}
        />
        {#if search !== ''}
          <button
            type="button"
            class="clear-search"
            title={$t('tags.manager.clearSearch')}
            aria-label={$t('tags.manager.clearSearch')}
            on:click={() => (search = '')}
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
          value={sort}
          on:change={(event) => (sort = event.currentTarget.value === 'name' ? 'name' : 'usage')}
        >
          <option value="usage">{$t('tags.manager.sort.usage')}</option>
          <option value="name">{$t('tags.manager.sort.name')}</option>
        </select>
      </label>
    </div>
  {/if}

  <TagFilterBar {filter} {count} {scope} on:change={changeFilter} on:scopeChange={changeScope} />

  <div class="panes">
    <div class="list-pane">
      {#if loading}
        <ListRowSkeleton count={6} size="compact" />
      {:else if loadError}
        <div class="load-error" role="alert">
          <p>{loadError}</p>
          <button type="button" class="btn btn-secondary" on:click={load}>
            {$t('tags.manager.retry')}
          </button>
        </div>
      {:else if libraryEmpty}
        <EmptyState icon="tag" title={emptyCopy?.[0]} description={emptyCopy?.[1]} />
      {:else if noMatch}
        <EmptyState title={$t('tags.manager.empty.noMatchTitle', { query: search.trim() })}>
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
          tags={visible}
          {clusters}
          selectedUuids={selected}
          pendingUuids={pending}
          label={$t('tags.manager.listLabel')}
          on:select={select}
        />
      {/if}
    </div>

    <div class="detail-pane">
      {#if selected.length > 0}
        <button type="button" class="btn btn-secondary btn-sm back-button" on:click={clearSelection}>
          {$t('tags.manager.back')}
        </button>
      {/if}
      {#if single}
        <TagDetailPanel
          tag={single}
          busy={busy === 'merge' ? null : busy}
          {canPromote}
          {files}
          {fileTotal}
          {filesLoading}
          {previewLoading}
          {deletePreview}
          {renameMergeImpact}
          on:rename={(event) => renameSingle(event.detail.name, false)}
          on:confirmRenameMerge={(event) => renameSingle(event.detail.name, true)}
          on:cancelRenameMerge={() => (renameMergeImpact = null)}
          on:previewDelete={previewDelete}
          on:confirmDelete={removeSelected}
          on:cancelDelete={() => (deletePreview = null)}
          on:promote={promoteSelected}
          on:share={shareSingle}
        />
      {:else if selectedEntries.length > 1}
        <TagBulkSummary
          tags={selectedEntries}
          suggestedSurvivorUuid={survivorHint}
          busy={busy === 'rename' ? null : busy}
          {canPromote}
          {previewLoading}
          {mergePreview}
          {deletePreview}
          on:previewMerge={(event) => previewMerge(event.detail.survivorUuid)}
          on:confirmMerge={(event) => mergeInto(event.detail.survivorUuid)}
          on:cancelMerge={() => (mergePreview = null)}
          on:previewDelete={previewDelete}
          on:confirmDelete={removeSelected}
          on:cancelDelete={() => (deletePreview = null)}
          on:promote={promoteSelected}
          on:clear={clearSelection}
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

{#if shareTarget}
  <TagShareModal
    tagUuid={shareTarget.uuid}
    tagName={shareTarget.name}
    on:close={() => (shareTarget = null)}
    on:changed={load}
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
