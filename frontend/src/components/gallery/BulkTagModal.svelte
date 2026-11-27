<script context="module" lang="ts">
  let instanceCount = 0;
</script>

<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';
  import { bulkTagFiles, createTag, listTags, listTagsOnFiles } from '$lib/api/tags';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { normalizeTagName } from '$lib/utils/tagName';
  import type {
    BulkTagAction,
    BulkTagActionResult,
    TagOnSelection,
  } from '$lib/types/tag';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import SearchableSelect from '$components/ui/SearchableSelect.svelte';
  import MetadataChips, { type MetadataChip } from '$components/ui/MetadataChips.svelte';

  export let isOpen = false;
  /** The direction the dialog opens in; changing it while open does nothing. */
  export let action: BulkTagAction = 'add_tag';
  export let fileUuids: string[] = [];
  /** Names already on the selection, when the caller knows them. */
  export let presentTagNames: string[] = [];

  interface Tally {
    changed: number;
    unchanged: number;
    failed: number;
  }

  interface Summary extends Tally {
    action: BulkTagAction;
    typed: string;
    name: string;
  }

  const dispatch = createEventDispatcher<{
    applied: { action: BulkTagAction; name: string } & Tally;
    close: void;
  }>();

  const MAX_SUGGESTIONS = 25;
  instanceCount += 1;
  const formId = `bulk-tag-form-${instanceCount}`;

  let mode: BulkTagAction = action;
  let name = '';
  let busy = false;
  let error = '';
  let summary: Summary | null = null;
  let libraryNames: string[] = [];
  let selectionTags: TagOnSelection[] = [];
  let selectionLoading = false;
  let selectionRequest = 0;
  let wasOpen = false;

  // These run first: they write the state the derived values below read.
  $: trackOpen(isOpen);
  // Keyed on the content of the selection, so a new array holding the same files is not a change.
  $: selectionKey = isOpen ? fileUuids.join('\u0000') : '';
  $: void reloadSelectionTags(selectionKey);

  $: adding = mode === 'add_tag';
  $: single = fileUuids.length === 1;
  $: presentNames = uniqueNames([...presentTagNames, ...selectionTags.map((tag) => tag.name)]);
  $: scoped = !adding && presentNames.length > 0;
  $: pool = scoped ? presentNames : libraryNames;
  $: canSubmit = name.trim() !== '' && fileUuids.length > 0 && !busy;
  $: hint = adding
    ? $t('gallery.bulk.tagModal.addHint')
    : scoped
      ? $t('gallery.bulk.tagModal.removeHintScoped')
      : $t('gallery.bulk.tagModal.removeHintAll');
  $: tabs = [
    {
      id: 'add_tag',
      label: $t('gallery.bulk.addTag'),
      title: $t('gallery.bulk.addTagTooltip'),
      disabled: busy,
    },
    {
      id: 'remove_tag',
      label: $t('gallery.bulk.removeTag'),
      title: $t('gallery.bulk.removeTagTooltip'),
      disabled: busy,
    },
  ] satisfies TabItem[];
  $: chips = selectionTags.map(
    (tag): MetadataChip => ({
      uuid: tag.uuid,
      name: tag.name,
      count: tag.file_count,
      total: tag.selection_size,
    })
  );


  function uniqueNames(names: string[]): string[] {
    return Array.from(new Set(names.filter((candidate) => candidate.trim() !== '')));
  }

  // Only the closed-to-open transition starts a fresh session; `action` is read here, not tracked.
  function trackOpen(open: boolean) {
    if (open === wasOpen) return;
    wasOpen = open;
    if (open) begin();
  }

  function begin() {
    mode = action;
    name = '';
    error = '';
    summary = null;
    busy = false;
    void loadLibraryNames();
  }

  async function loadLibraryNames() {
    try {
      libraryNames = (await listTags()).map((tag) => tag.name);
    } catch (err) {
      console.error('Could not load the tag library:', err);
      libraryNames = [];
    }
  }

  async function reloadSelectionTags(key: string = selectionKey) {
    const request = ++selectionRequest;
    selectionTags = [];
    if (key === '') {
      selectionLoading = false;
      return;
    }
    selectionLoading = true;
    try {
      const loaded = await listTagsOnFiles(fileUuids);
      if (request === selectionRequest) selectionTags = loaded;
    } catch {
      // Without the chips the dialog still works; Remove falls back to the whole library.
    } finally {
      if (request === selectionRequest) selectionLoading = false;
    }
  }

  function suggest(query: string): Promise<string[]> {
    const wanted = normalizeTagName(query);
    return Promise.resolve(
      pool.filter((candidate) => normalizeTagName(candidate).includes(wanted)).slice(0, MAX_SUGGESTIONS),
    );
  }

  function tally(results: BulkTagActionResult[]): Tally {
    const counts: Tally = { changed: 0, unchanged: 0, failed: 0 };
    for (const result of results) {
      if (!result.success || result.outcome === 'failed') counts.failed += 1;
      else if (result.outcome === 'added' || result.outcome === 'removed') counts.changed += 1;
      else counts.unchanged += 1;
    }
    return counts;
  }

  async function resolveName(direction: BulkTagAction, typed: string): Promise<string> {
    if (direction === 'add_tag') return (await createTag(typed)).name;
    const wanted = normalizeTagName(typed);
    return pool.find((candidate) => normalizeTagName(candidate) === wanted) ?? typed;
  }

  function reportFailure(err: unknown) {
    error = getErrorMessage(err, $t('gallery.bulk.tagModal.requestFailed'));
  }

  async function submit() {
    if (!canSubmit) return;
    const typed = name.trim();
    const direction = mode;
    error = '';
    summary = null;
    busy = true;
    try {
      const resolved = await resolveName(direction, typed);
      const counts = tally(await bulkTagFiles(fileUuids, direction, resolved));
      summary = { action: direction, typed, name: resolved, ...counts };
      dispatch('applied', { action: direction, name: resolved, ...counts });
    } catch (err) {
      reportFailure(err);
    } finally {
      busy = false;
    }
  }

  async function removeChip(event: CustomEvent<MetadataChip>) {
    const [file] = fileUuids;
    if (!single || busy || !file) return;
    const chip = event.detail;
    busy = true;
    error = '';
    try {
      const counts = tally(await bulkTagFiles([file], 'remove_tag', chip.name));
      await reloadSelectionTags();
      dispatch('applied', { action: 'remove_tag', name: chip.name, ...counts });
    } catch (err) {
      reportFailure(err);
    } finally {
      busy = false;
    }
  }

  function switchMode(event: CustomEvent<string>) {
    const next: BulkTagAction = event.detail === 'remove_tag' ? 'remove_tag' : 'add_tag';
    if (busy || next === mode) return;
    mode = next;
    summary = null;
    error = '';
  }
</script>

<BaseModal
  {isOpen}
  size="sm"
  title={adding
    ? $t('gallery.bulk.tagModal.addTitle', { count: fileUuids.length })
    : $t('gallery.bulk.tagModal.removeTitle', { count: fileUuids.length })}
  onClose={() => dispatch('close')}
>
  <form class="bulk-tag-form" id={formId} on:submit|preventDefault={submit}>
    <Tabs {tabs} activeId={mode} ariaLabel={$t('gallery.bulk.addOrEditTags')} on:change={switchMode} />

    {#if selectionLoading}
      <div class="selection-loading">
        <Spinner size="small" label={$t('common.loading')} />
      </div>
    {:else if selectionTags.length > 0}
      <div class="current-tags">
        <span class="current-label">
          {single
            ? $t('gallery.bulk.tagModal.currentSingle')
            : $t('gallery.bulk.tagModal.currentMulti')}
        </span>
        <MetadataChips
          {chips}
          removable={single}
          disabled={busy}
          removeLabel={(chipName) => $t('gallery.bulk.tagModal.removeChip', { name: chipName })}
          coverageLabel={(count, total) => $t('gallery.bulk.tagModal.onCount', { count, total })}
          overflowLabel={(count) => $t('gallery.bulk.tagModal.moreTags', { count })}
          maxVisible={single ? 40 : 10}
          on:remove={removeChip}
        />
      </div>
    {/if}

    <label class="name-field">
      <span class="field-label">{$t('gallery.bulk.tagModal.label')}</span>
      <SearchableSelect
        bind:value={name}
        fetchFn={suggest}
        getLabel={(suggestion) => suggestion}
        minChars={0}
        debounceMs={120}
        emptyLabel={$t('gallery.bulk.tagModal.noSuggestions')}
        placeholder={adding
          ? $t('gallery.bulk.tagModal.addPlaceholder')
          : $t('gallery.bulk.tagModal.removePlaceholder')}
        on:select={(event) => (name = event.detail)}
      />
    </label>

    <p class="hint">{hint}</p>

    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}

    {#if summary}
      <section class="result" role="status" aria-live="polite">
        <h3>{$t('gallery.bulk.tagModal.resultTitle')}</h3>
        {#if summary.name !== summary.typed}
          <p>{$t('gallery.bulk.tagModal.resolved', { name: summary.name, typed: summary.typed })}</p>
        {/if}
        {#if summary.action === 'add_tag'}
          <p>{$t('gallery.bulk.tagModal.addedCount', { count: summary.changed, name: summary.name })}</p>
          {#if summary.unchanged > 0}
            <p>{$t('gallery.bulk.tagModal.alreadyPresentCount', { count: summary.unchanged })}</p>
          {/if}
        {:else}
          <p>{$t('gallery.bulk.tagModal.removedCount', { count: summary.changed, name: summary.name })}</p>
          {#if summary.unchanged > 0}
            <p>{$t('gallery.bulk.tagModal.notPresentCount', { count: summary.unchanged })}</p>
          {/if}
        {/if}
        {#if summary.failed > 0}
          <p class="failed">{$t('gallery.bulk.tagModal.failedCount', { count: summary.failed })}</p>
        {/if}
      </section>
    {/if}
  </form>

  <svelte:fragment slot="footer">
    <button
      type="button"
      class="btn btn-secondary btn-lg"
      disabled={busy}
      on:click={() => dispatch('close')}
    >
      {summary ? $t('gallery.bulk.tagModal.done') : $t('gallery.bulk.tagModal.cancel')}
    </button>
    <button type="submit" form={formId} class="btn btn-primary btn-lg" disabled={!canSubmit}>
      {#if busy}
        <Spinner size="small" />
        {$t('gallery.bulk.tagModal.applying')}
      {:else if adding}
        {$t('gallery.bulk.tagModal.addSubmit')}
      {:else}
        {$t('gallery.bulk.tagModal.removeSubmit')}
      {/if}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .bulk-tag-form {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    color: var(--text-color);
  }

  .current-tags {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
  }

  .current-label {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
  }

  .field-label {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
  }

  .selection-loading {
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .name-field {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .hint {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .error {
    margin: 0;
    padding-block: var(--space-2);
    padding-inline: var(--space-3);
    border: 1px solid var(--error-border);
    border-radius: var(--radius-md);
    background: var(--error-bg);
    color: var(--error-text);
    font-size: var(--font-size-sm);
  }

  .result {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-secondary);
    font-size: var(--font-size-sm);
  }

  .result h3 {
    margin: 0;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
  }

  .result p {
    margin: 0;
  }

  .result .failed {
    color: var(--warning-text);
  }
</style>
