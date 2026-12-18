<script module lang="ts">
  import type { BulkTagAction } from '$lib/types/tag';
  import type { BulkTagTally } from './BulkTagResult.svelte';

  /** What the dialog reports to its parent after a successful add or remove. */
  export interface BulkTagApplied extends BulkTagTally {
    action: BulkTagAction;
    name: string;
  }
</script>

<script lang="ts">
  import { untrack } from 'svelte';
  import { t } from '$stores/app/locale';
  import { bulkTagFiles, createTag, listTags, listTagsOnFiles } from '$lib/api/tags';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { latestOnly } from '$lib/utils/latestOnly';
  import { normalizeTagName } from '$lib/utils/tagName';
  import type { BulkTagActionResult, TagOnSelection } from '$lib/types/tag';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import SearchableSelect from '$components/ui/SearchableSelect.svelte';
  import MetadataChips, { type MetadataChip } from '$components/ui/MetadataChips.svelte';
  import BulkTagResult, { type BulkTagSummary } from './BulkTagResult.svelte';

  interface Props {
    isOpen?: boolean;
    /** The direction the dialog opens in; changing it while open does nothing. */
    action?: BulkTagAction;
    fileUuids?: string[];
    /** Names already on the selection, when the caller knows them. */
    presentTagNames?: string[];
    onapplied?: (applied: BulkTagApplied) => void;
    onclose?: () => void;
  }

  const {
    isOpen = false,
    action = 'add_tag',
    fileUuids = [],
    presentTagNames = [],
    onapplied,
    onclose,
  }: Props = $props();

  const MAX_SUGGESTIONS = 25;
  const uid = $props.id();
  const formId = `bulk-tag-form-${uid}`;

  let mode = $state<BulkTagAction>('add_tag');
  let name = $state('');
  let busy = $state(false);
  let error = $state('');
  let summary = $state<BulkTagSummary | null>(null);
  let libraryNames = $state<string[]>([]);
  let selectionTags = $state<TagOnSelection[]>([]);
  let selectionLoading = $state(false);

  const selectionLoad = latestOnly(listTagsOnFiles);

  // A fresh session starts on each closed-to-open change only: while the dialog stays open a
  // different `action` is ignored, whatever else about the props was re-set.
  let wasOpen = false;
  $effect.pre(() => {
    const open = isOpen;
    if (open && !wasOpen) untrack(beginSession);
    wasOpen = open;
  });
  // Keyed on the content of the selection, so a new array holding the same files is no change.
  const selectionKey = $derived(isOpen ? fileUuids.join('\u0000') : '');
  $effect.pre(() => {
    const key = selectionKey;
    untrack(() => void loadSelectionTags(key === '' ? [] : [...fileUuids]));
  });

  const adding = $derived(mode === 'add_tag');
  const single = $derived(fileUuids.length === 1);
  const presentNames = $derived(
    distinctNames([...presentTagNames, ...selectionTags.map((tag) => tag.name)])
  );
  const scoped = $derived(!adding && presentNames.length > 0);
  const pool = $derived(scoped ? presentNames : libraryNames);
  const canSubmit = $derived(name.trim() !== '' && fileUuids.length > 0 && !busy);
  const hint = $derived(
    $t(
      adding
        ? 'gallery.bulk.tagModal.addHint'
        : scoped
          ? 'gallery.bulk.tagModal.removeHintScoped'
          : 'gallery.bulk.tagModal.removeHintAll'
    )
  );
  const tabs = $derived([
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
  ] satisfies TabItem[]);
  const chips = $derived(
    selectionTags.map(
      (tag): MetadataChip => ({
        uuid: tag.uuid,
        name: tag.name,
        count: tag.file_count,
        total: tag.selection_size,
      })
    )
  );

  function distinctNames(names: string[]): string[] {
    return [...new Set(names.filter((candidate) => candidate.trim() !== ''))];
  }

  function beginSession() {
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

  async function loadSelectionTags(uuids: string[]) {
    selectionTags = [];
    if (uuids.length === 0) {
      selectionLoad.invalidate();
      selectionLoading = false;
      return;
    }
    selectionLoading = true;
    const outcome = await selectionLoad(uuids);
    if (outcome.kind === 'superseded') return;
    selectionLoading = false;
    // Without the chips the dialog still works; Remove falls back to the whole library.
    if (outcome.kind === 'ok') selectionTags = outcome.value;
  }

  function suggest(query: string): Promise<string[]> {
    const wanted = normalizeTagName(query);
    return Promise.resolve(
      pool
        .filter((candidate) => normalizeTagName(candidate).includes(wanted))
        .slice(0, MAX_SUGGESTIONS)
    );
  }

  function tallyOf(results: BulkTagActionResult[]): BulkTagTally {
    const tally: BulkTagTally = { changed: 0, unchanged: 0, failed: 0 };
    for (const { success, outcome } of results) {
      if (!success || outcome === 'failed') tally.failed += 1;
      else if (outcome === 'added' || outcome === 'removed') tally.changed += 1;
      else tally.unchanged += 1;
    }
    return tally;
  }

  /** The tag name the server will act on: created (or found) for an add, matched for a remove. */
  async function resolveName(direction: BulkTagAction, typed: string): Promise<string> {
    if (direction === 'add_tag') return (await createTag(typed)).name;
    const wanted = normalizeTagName(typed);
    return pool.find((candidate) => normalizeTagName(candidate) === wanted) ?? typed;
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
      const tally = tallyOf(await bulkTagFiles(fileUuids, direction, resolved));
      summary = { action: direction, typed, name: resolved, ...tally };
      onapplied?.({ action: direction, name: resolved, ...tally });
    } catch (err) {
      error = getErrorMessage(err, $t('gallery.bulk.tagModal.requestFailed'));
    } finally {
      busy = false;
    }
  }

  async function removeChip(chip: MetadataChip) {
    const [file] = fileUuids;
    if (!single || busy || !file) return;
    busy = true;
    error = '';
    try {
      const tally = tallyOf(await bulkTagFiles([file], 'remove_tag', chip.name));
      await loadSelectionTags([...fileUuids]);
      onapplied?.({ action: 'remove_tag', name: chip.name, ...tally });
    } catch (err) {
      error = getErrorMessage(err, $t('gallery.bulk.tagModal.requestFailed'));
    } finally {
      busy = false;
    }
  }

  function switchMode(next: string) {
    const direction: BulkTagAction = next === 'remove_tag' ? 'remove_tag' : 'add_tag';
    if (busy || direction === mode) return;
    mode = direction;
    summary = null;
    error = '';
  }
</script>

<BaseModal
  {isOpen}
  size="sm"
  title={$t(adding ? 'gallery.bulk.tagModal.addTitle' : 'gallery.bulk.tagModal.removeTitle', {
    count: fileUuids.length,
  })}
  onClose={() => onclose?.()}
>
  <form
    class="bulk-tag-form"
    id={formId}
    onsubmit={(event) => {
      event.preventDefault();
      void submit();
    }}
  >
    <Tabs
      {tabs}
      activeId={mode}
      ariaLabel={$t('gallery.bulk.addOrEditTags')}
      on:change={(event) => switchMode(event.detail)}
    />

    {#if selectionLoading}
      <div class="selection-loading">
        <Spinner size="small" label={$t('common.loading')} />
      </div>
    {:else if selectionTags.length > 0}
      <div class="current-tags">
        <span class="field-label">
          {$t(
            single ? 'gallery.bulk.tagModal.currentSingle' : 'gallery.bulk.tagModal.currentMulti'
          )}
        </span>
        <MetadataChips
          {chips}
          removable={single}
          disabled={busy}
          removeLabel={(chipName) => $t('gallery.bulk.tagModal.removeChip', { name: chipName })}
          coverageLabel={(count, total) => $t('gallery.bulk.tagModal.onCount', { count, total })}
          overflowLabel={(count) => $t('gallery.bulk.tagModal.moreTags', { count })}
          maxVisible={single ? 40 : 10}
          on:remove={(event) => removeChip(event.detail)}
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
        placeholder={$t(
          adding
            ? 'gallery.bulk.tagModal.addPlaceholder'
            : 'gallery.bulk.tagModal.removePlaceholder'
        )}
        on:select={(event) => (name = event.detail)}
      />
    </label>

    <p class="hint">{hint}</p>

    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}

    {#if summary}
      <BulkTagResult {summary} />
    {/if}
  </form>

  <svelte:fragment slot="footer">
    <button
      type="button"
      class="btn btn-secondary btn-lg"
      disabled={busy}
      onclick={() => onclose?.()}
    >
      {$t(summary ? 'gallery.bulk.tagModal.done' : 'gallery.bulk.tagModal.cancel')}
    </button>
    <button type="submit" form={formId} class="btn btn-primary btn-lg" disabled={!canSubmit}>
      {#if busy}
        <Spinner size="small" />
        {$t('gallery.bulk.tagModal.applying')}
      {:else}
        {$t(adding ? 'gallery.bulk.tagModal.addSubmit' : 'gallery.bulk.tagModal.removeSubmit')}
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
</style>
