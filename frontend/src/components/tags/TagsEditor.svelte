<script lang="ts">
  import { onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { addTagToFile, findSimilarTag, listTags, removeTagFromFile } from '$lib/api/tags';
  import { reportHoldRefusal } from '$lib/legalHold/refusal';
  import { getErrorCode, getErrorMessage, getErrorStatus } from '$lib/utils/apiError';
  import { cleanTagName, clampTagNameInput, normalizeTagName } from '$lib/utils/tagName';
  import type { Tag, TagWithCount } from '$lib/types/tag';
  import AISuggestionsDropdown from '$components/tags/AISuggestionsDropdown.svelte';
  import AppliedTags from '$components/tagsEditor/AppliedTags.svelte';
  import LibraryPicker from '$components/tagsEditor/LibraryPicker.svelte';
  import NearMatchPrompt from '$components/tagsEditor/NearMatchPrompt.svelte';

  interface AiSuggestion {
    name: string;
    confidence: number;
    rationale?: string;
  }

  /** A typed name that is close to an existing tag, waiting for the person's answer. */
  interface NearMatch {
    typed: string;
    name: string;
    suggestion: AiSuggestion | null;
  }

  interface Props {
    fileId?: string;
    /** The file's tags. */
    tags?: Tag[];
    aiSuggestions?: AiSuggestion[];
    ontagsupdated?: (tags: Tag[]) => void;
    onaisuggestionaccepted?: (suggestion: AiSuggestion) => void;
  }

  const {
    fileId = '',
    tags: tagsProp = [],
    aiSuggestions = [],
    ontagsupdated,
    onaisuggestionaccepted,
  }: Props = $props();

  // An add or remove shows at once; a new list from the parent replaces that edit.
  let edited = $state.raw<Tag[] | null>(null);
  $effect.pre(() => {
    void tagsProp;
    edited = null;
  });
  const tags = $derived(edited ?? tagsProp);

  const SUGGESTED_LIMIT = 5;

  let library = $state<TagWithCount[]>([]);
  let inputText = $state('');
  let busy = $state(false);
  let notice = $state('');
  let nearMatch = $state<NearMatch | null>(null);

  const onFileNames = $derived(tags.map((tag) => normalizeTagName(tag.name)));
  const offeredAi = $derived(
    aiSuggestions.filter((suggestion) => !onFileNames.includes(normalizeTagName(suggestion.name)))
  );
  const offerable = $derived.by(() => {
    const onFile = new Set(tags.map((tag) => tag.uuid));
    const aiOffered = offeredAi.map((suggestion) => normalizeTagName(suggestion.name));
    return library.filter((tag) => {
      const key = normalizeTagName(tag.name);
      return !onFile.has(tag.uuid) && !onFileNames.includes(key) && !aiOffered.includes(key);
    });
  });
  // `sort` is stable, so tags with equal usage keep the order the server sent them in.
  const suggested = $derived(
    [...offerable].sort((a, b) => b.usage_count - a.usage_count).slice(0, SUGGESTED_LIMIT)
  );
  const options = $derived(
    offerable.map((tag) => ({ id: tag.uuid, name: tag.name, count: tag.usage_count }))
  );
  const autoAppliedNames = $derived(
    tags.filter((tag) => tag.source === 'auto_ai').map((tag) => tag.name)
  );
  const typedName = $derived(inputText.trim());

  onMount(() => {
    void loadLibrary();
  });

  async function loadLibrary() {
    try {
      library = (await listTags()).filter((tag) => tag && tag.uuid && tag.name);
    } catch (err) {
      console.error('Failed to load tags:', err);
      toastFailure(err, 'tags.failedToLoad');
    }
  }

  /** The toast for a failed request: sign-in lost, no network (optional), or the given fallback. */
  function toastFailure(err: unknown, fallbackKey: string, mentionNetwork = true) {
    if (getErrorStatus(err) === 401) toastStore.error($t('tags.unauthorizedLogin'));
    else if (mentionNetwork && getErrorCode(err) === 'ERR_NETWORK') {
      toastStore.error($t('tags.networkError'));
    } else toastStore.error($t(fallbackKey));
  }

  function announce(text: string) {
    notice = text;
    if (text) toastStore.info(text);
  }

  function attach(tag: Tag) {
    edited = [...tags, tag];
    ontagsupdated?.(edited);
  }

  /** What the server said was wrong, in its own words, or nothing. */
  function serverDetail(err: unknown): string {
    const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data
      ?.detail;
    return detail == null ? '' : getErrorMessage({ response: { data: { detail } } }, '');
  }

  function reportCreateFailure(err: unknown) {
    if (getErrorStatus(err) === 401) {
      toastStore.error($t('tags.unauthorizedLogin'));
      return;
    }
    const detail = serverDetail(err);
    toastStore.error(
      detail ? $t('tags.failedToCreateWithDetail', { detail }) : $t('tags.failedToCreate')
    );
  }

  /** Put `name` on the file and report what happened; false when it could not be applied. */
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
      if (!reportHoldRefusal(err)) reportCreateFailure(err);
      return false;
    } finally {
      busy = false;
    }
  }

  /**
   * The server's closest existing tag for `name`, null when none is close, or undefined when
   * the question failed (already reported), so nothing is created without that answer.
   */
  async function lookUpSimilar(name: string): Promise<Tag | null | undefined> {
    busy = true;
    try {
      return await findSimilarTag(name);
    } catch (err) {
      console.error('Failed to look for a similar tag:', err);
      reportCreateFailure(err);
      return undefined;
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
      const similar = await lookUpSimilar(cleaned);
      if (similar === undefined) return false;
      if (similar !== null && normalizeTagName(similar.name) !== key) {
        nearMatch = { typed: cleaned, name: similar.name, suggestion };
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
    if (suggestion) onaisuggestionaccepted?.(suggestion);
  }

  async function addFromLibrary(uuid: string) {
    const picked = library.find((candidate) => candidate.uuid === uuid);
    if (busy || !picked) return;
    busy = true;
    try {
      const added = await addTagToFile(fileId, picked.name);
      if (!tags.some((tag) => tag.uuid === added.uuid)) attach(added);
    } catch (err) {
      console.error('Failed to add tag:', err);
      if (!reportHoldRefusal(err)) toastFailure(err, 'tags.failedToAdd', false);
    } finally {
      busy = false;
    }
  }

  async function removeTag(target: Tag) {
    if (busy) return;
    notice = '';
    nearMatch = null;
    busy = true;
    try {
      await removeTagFromFile(fileId, target.name);
      const remaining = tags.filter((tag) => tag.uuid !== target.uuid);
      if (remaining.length !== tags.length) {
        edited = remaining;
        ontagsupdated?.(remaining);
      }
    } catch (err) {
      console.error('Failed to remove tag:', err);
      if (!reportHoldRefusal(err)) toastFailure(err, 'tags.failedToRemove');
    } finally {
      busy = false;
    }
  }

  async function acceptAiSuggestion(suggestion: AiSuggestion) {
    inputText = suggestion.name;
    if (await submitTyped(suggestion)) onaisuggestionaccepted?.(suggestion);
  }

  function submitOnEnter(event: KeyboardEvent) {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    if (typedName !== '') void submitTyped();
  }
</script>

<div class="tags-editor">
  <AppliedTags {tags} {busy} onremove={removeTag} />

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
      oninput={(event) => (inputText = clampTagNameInput(event))}
      onkeydown={submitOnEnter}
    />
    {#if typedName !== ''}
      <button
        type="button"
        class="btn btn-primary btn-sm tag-add-button"
        title={$t('tags.createAndAddHint', { tagName: typedName })}
        disabled={busy}
        onclick={() => submitTyped()}
      >
        {$t('tags.add')}
      </button>
    {/if}
  </div>

  {#if nearMatch}
    <NearMatchPrompt
      typed={nearMatch.typed}
      name={nearMatch.name}
      {busy}
      onanswer={answerNearMatch}
    />
  {/if}

  {#if offeredAi.length > 0}
    <AISuggestionsDropdown
      suggestions={offeredAi}
      type="tag"
      loading={busy}
      autoAppliedTags={autoAppliedNames}
      on:accept={(event) => acceptAiSuggestion(event.detail.suggestion)}
    />
  {/if}

  {#if offerable.length > 0}
    <LibraryPicker {suggested} {options} {busy} onpick={addFromLibrary} />
  {/if}
</div>

<style>
  .tags-editor {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    color: var(--text-color);
  }

  .notice {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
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
</style>
