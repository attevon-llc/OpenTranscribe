<script lang="ts">
  import { createEventDispatcher, onMount } from 'svelte';
  import { t } from '$stores/locale';
  import { toastStore } from '$stores/toast';
  import { addTagToFile, listTags, removeTagFromFile } from '$lib/api/tags';
  import { reportHoldRefusal } from '$lib/legalHold/refusal';
  import { getErrorCode, getErrorMessage, getErrorStatus } from '$lib/utils/apiError';
  import {
    cleanTagName,
    clampTagNameInput,
    findSimilarTagName,
    normalizeTagName,
  } from '$lib/utils/tagName';
  import type { Tag, TagWithCount } from '$lib/types/tag';
  import AISuggestionsDropdown from '$components/AISuggestionsDropdown.svelte';
  import SearchableMultiSelect from '$components/SearchableMultiSelect.svelte';

  interface AiSuggestion {
    name: string;
    confidence: number;
    rationale?: string;
  }

  /** A typed name that is close to an existing tag, waiting for the user's answer. */
  interface NearMatch {
    typed: string;
    name: string;
    suggestion: AiSuggestion | null;
  }

  export let fileId = '';
  export let tags: Tag[] = [];
  export let aiSuggestions: AiSuggestion[] = [];

  const dispatch = createEventDispatcher<{
    tagsUpdated: { tags: Tag[] };
    aiSuggestionAccepted: { suggestion: AiSuggestion };
  }>();

  const SUGGESTED_LIMIT = 5;

  let library: TagWithCount[] = [];
  let inputText = '';
  let busy = false;
  let notice = '';
  let nearMatch: NearMatch | null = null;

  $: onFileNames = tags.map((tag) => normalizeTagName(tag.name));
  $: onFileUuids = tags.map((tag) => tag.uuid);
  $: offeredAi = aiSuggestions.filter(
    (suggestion) => !onFileNames.includes(normalizeTagName(suggestion.name))
  );
  $: offeredAiNames = offeredAi.map((suggestion) => normalizeTagName(suggestion.name));
  $: offerable = library.filter((tag) => {
    const key = normalizeTagName(tag.name);
    return !onFileUuids.includes(tag.uuid) && !onFileNames.includes(key) && !offeredAiNames.includes(key);
  });
  // `sort` is stable, so tags with equal usage keep the order the server sent them in.
  $: suggested = [...offerable].sort((a, b) => b.usage_count - a.usage_count).slice(0, SUGGESTED_LIMIT);
  $: dropdownOptions = offerable.map((tag) => ({ id: tag.uuid, name: tag.name, count: tag.usage_count }));
  $: autoAppliedTags = tags.flatMap((tag) => (tag.source === 'auto_ai' ? [tag.name] : []));
  $: typedName = inputText.trim();

  onMount(async () => {
    try {
      const loaded = await listTags();
      library = loaded.filter((tag) => tag && tag.uuid && tag.name);
    } catch (err) {
      console.error('Failed to load tags:', err);
      if (getErrorStatus(err) === 401) toastStore.error($t('tags.unauthorizedLogin'));
      else if (getErrorCode(err) === 'ERR_NETWORK') toastStore.error($t('tags.networkError'));
      else toastStore.error($t('tags.failedToLoad'));
    }
  });

  function announce(text: string) {
    notice = text;
    if (text) toastStore.info(text);
  }

  function attach(tag: Tag) {
    tags = [...tags, tag];
    dispatch('tagsUpdated', { tags });
  }

  /** The server's own `detail`, rendered the way `getErrorMessage` renders it, and nothing else. */
  function serverDetail(err: unknown): string {
    const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data
      ?.detail;
    return detail == null ? '' : getErrorMessage({ response: { data: { detail } } }, '');
  }

  function failedToCreate(err: unknown) {
    if (getErrorStatus(err) === 401) {
      toastStore.error($t('tags.unauthorizedLogin'));
      return;
    }
    const detail = serverDetail(err);
    toastStore.error(
      detail ? $t('tags.failedToCreateWithDetail', { detail }) : $t('tags.failedToCreate')
    );
  }

  async function apply(name: string, typed: string): Promise<boolean> {
    busy = true;
    try {
      const added = await addTagToFile(fileId, name);
      if (!added?.uuid || !added.name) throw new Error('The server returned no tag');
      if (!library.some((tag) => tag.uuid === added.uuid)) {
        library = [...library, { ...added, usage_count: 0 }];
      }
      if (tags.some((tag) => tag.uuid === added.uuid)) {
        announce($t('tags.alreadyOnFile', { name: added.name }));
      } else {
        attach(added);
        announce(added.name !== typed ? $t('tags.resolvedTo', { name: added.name, typed }) : '');
      }
      inputText = '';
      return true;
    } catch (err) {
      console.error('Failed to add tag:', err);
      if (!reportHoldRefusal(err)) failedToCreate(err);
      return false;
    } finally {
      busy = false;
    }
  }

  /** Returns whether the name was applied now (a near-match question defers it). */
  async function submitTyped(suggestion: AiSuggestion | null = null): Promise<boolean> {
    if (busy) return false;
    const cleaned = cleanTagName(inputText);
    const key = normalizeTagName(cleaned);
    if (key === '') {
      toastStore.error($t('tags.nameRequired'));
      return false;
    }
    notice = '';
    nearMatch = null;
    if (!library.some((tag) => normalizeTagName(tag.name) === key)) {
      const similar = findSimilarTagName(
        cleaned,
        library.map((tag) => tag.name)
      );
      if (similar !== null) {
        nearMatch = { typed: cleaned, name: similar, suggestion };
        return false;
      }
    }
    return apply(cleaned, cleaned);
  }

  async function answerNearMatch(useExisting: boolean) {
    if (busy || !nearMatch) return;
    const { typed, name, suggestion } = nearMatch;
    if (!(await apply(useExisting ? name : typed, typed))) return;
    nearMatch = null;
    if (suggestion) dispatch('aiSuggestionAccepted', { suggestion });
  }

  async function addExisting(uuid: string) {
    const tag = library.find((candidate) => candidate.uuid === uuid);
    if (busy || !tag) return;
    busy = true;
    try {
      const added = await addTagToFile(fileId, tag.name);
      if (!tags.some((tag) => tag.uuid === added.uuid)) attach(added);
    } catch (err) {
      console.error('Failed to add tag:', err);
      if (reportHoldRefusal(err)) return;
      toastStore.error(
        getErrorStatus(err) === 401 ? $t('tags.unauthorizedLogin') : $t('tags.failedToAdd')
      );
    } finally {
      busy = false;
    }
  }

  async function removeTag(tag: Tag) {
    if (busy) return;
    notice = '';
    nearMatch = null;
    busy = true;
    try {
      await removeTagFromFile(fileId, tag.name);
      const remaining = tags.filter((candidate) => candidate.uuid !== tag.uuid);
      if (remaining.length !== tags.length) {
        tags = remaining;
        dispatch('tagsUpdated', { tags });
      }
    } catch (err) {
      console.error('Failed to remove tag:', err);
      if (reportHoldRefusal(err)) return;
      if (getErrorStatus(err) === 401) toastStore.error($t('tags.unauthorizedLogin'));
      else if (getErrorCode(err) === 'ERR_NETWORK') toastStore.error($t('tags.networkError'));
      else toastStore.error($t('tags.failedToRemove'));
    } finally {
      busy = false;
    }
  }

  async function acceptAiSuggestion(event: CustomEvent<{ suggestion: AiSuggestion }>) {
    const { suggestion } = event.detail;
    inputText = suggestion.name;
    if (await submitTyped(suggestion)) dispatch('aiSuggestionAccepted', { suggestion });
  }

  function onKeydown(event: KeyboardEvent) {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    if (typedName !== '') void submitTyped();
  }
</script>

<div class="tags-editor">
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
            on:click={() => removeTag(tag)}
          >
            <span aria-hidden="true">×</span>
          </button>
        </span>
      {/each}
    </div>
  {/if}

  {#if notice}
    <p class="notice" role="status" aria-live="polite">{notice}</p>
  {/if}

  <div class="input-row">
    <input
      type="text"
      class="tag-input"
      value={inputText}
      placeholder={$t('tags.addTagPlaceholder')}
      title={$t('tags.typeNewTagHint')}
      disabled={busy}
      on:input={(event) => (inputText = clampTagNameInput(event))}
      on:keydown={onKeydown}
    />
    {#if typedName !== ''}
      <button
        type="button"
        class="btn btn-primary btn-sm tag-add-button"
        title={$t('tags.createAndAddHint', { tagName: typedName })}
        disabled={busy}
        on:click={() => submitTyped()}
      >
        {$t('tags.add')}
      </button>
    {/if}
  </div>

  {#if nearMatch}
    <div class="near-match" role="status" aria-live="polite">
      <p>{$t('tags.nearMatch.question', { name: nearMatch.name, typed: nearMatch.typed })}</p>
      <div class="near-match-actions">
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          disabled={busy}
          on:click={() => answerNearMatch(true)}
        >
          {$t('tags.nearMatch.accept', { name: nearMatch.name })}
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          disabled={busy}
          on:click={() => answerNearMatch(false)}
        >
          {$t('tags.nearMatch.decline', { typed: nearMatch.typed })}
        </button>
      </div>
    </div>
  {/if}

  {#if offeredAi.length > 0}
    <AISuggestionsDropdown
      suggestions={offeredAi}
      type="tag"
      loading={busy}
      {autoAppliedTags}
      on:accept={acceptAiSuggestion}
    />
  {/if}

  {#if offerable.length > 0}
    <div class="library">
      <span class="section-label">{$t('tags.suggested')}</span>
      <div class="suggested-list">
        {#each suggested as tag (tag.uuid)}
          <button
            type="button"
            class="suggested-tag"
            title={$t('tags.addExistingTagHint', { tagName: tag.name })}
            disabled={busy}
            on:click={() => addExisting(tag.uuid)}
          >
            {tag.name}
          </button>
        {/each}
      </div>
      <span class="section-label">{$t('tags.selectFromAllTags')}</span>
      <SearchableMultiSelect
        options={dropdownOptions}
        selectedIds={[]}
        placeholder={$t('tags.addFromLibraryPlaceholder')}
        showCounts
        disabled={busy}
        on:select={(event) => addExisting(String(event.detail.id))}
      />
    </div>
  {/if}
</div>

<style>
  .tags-editor {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    color: var(--text-color);
  }

  .no-tags,
  .notice {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .tags-list,
  .suggested-list {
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

  .input-row {
    display: flex;
    align-items: center;
  }

  .tag-input {
    flex: 1;
    min-width: 0;
  }

  .tag-add-button {
    flex-shrink: 0;
    margin-inline-start: var(--space-2);
  }

  .near-match {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding-block: var(--space-2-5);
    padding-inline: var(--space-3);
    border: 1px solid var(--warning-border);
    border-radius: var(--radius-lg);
    background: var(--warning-bg);
    font-size: var(--font-size-sm);
  }

  .near-match p {
    margin: 0;
  }

  .near-match-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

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
</style>
