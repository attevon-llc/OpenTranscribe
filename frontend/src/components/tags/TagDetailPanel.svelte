<script lang="ts">
  import './tag-panels.css';
  import { tick, untrack } from 'svelte';
  import { resolve } from '$app/paths';
  import { t } from '$stores/app/locale';
  import { clampTagNameInput, normalizeTagName } from '$lib/utils/tagName';
  import type { TagImpact, TaggedFile } from '$lib/types/tag';
  import Badge from '$components/ui/Badge.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import ImpactConfirm from './ImpactConfirm.svelte';
  import { tagOriginKey, type TagListEntry } from './TagList.svelte';

  interface Props {
    tag: TagListEntry;
    busy?: 'rename' | 'delete' | 'promote' | null;
    /** Whether the caller may publish a tag into the shared vocabulary. */
    canPromote?: boolean;
    files?: TaggedFile[];
    fileTotal?: number;
    filesLoading?: boolean;
    previewLoading?: boolean;
    deletePreview?: TagImpact | null;
    /** Set when a rename would fold this tag into an existing one and needs confirming. */
    renameMergeImpact?: TagImpact | null;
    onrename?: (name: string) => void;
    onconfirmrenamemerge?: (name: string) => void;
    oncancelrenamemerge?: () => void;
    onpreviewdelete?: () => void;
    onconfirmdelete?: () => void;
    oncanceldelete?: () => void;
    onpromote?: () => void;
    onshare?: () => void;
  }

  const {
    tag,
    busy = null,
    canPromote = false,
    files = [],
    fileTotal = 0,
    filesLoading = false,
    previewLoading = false,
    deletePreview = null,
    renameMergeImpact = null,
    onrename,
    onconfirmrenamemerge,
    oncancelrenamemerge,
    onpreviewdelete,
    onconfirmdelete,
    oncanceldelete,
    onpromote,
    onshare,
  }: Props = $props();

  const uid = $props.id();
  const fieldId = `tag-rename-${uid}`;
  const errorId = `tag-rename-error-${uid}`;

  let editing = $state(false);
  let draft = $state('');
  let nameError = $state('');
  /** The name the last rename request carried; the merge warning is about this one. */
  let submittedName = $state<string | null>(null);
  let field = $state<HTMLInputElement>();

  const renaming = $derived(busy === 'rename');
  const canShare = $derived(tag.can_write && tag.ownership !== 'system');
  const promotable = $derived(canPromote && tag.ownership === 'mine');

  function closeEditor() {
    editing = false;
    nameError = '';
    submittedName = null;
  }

  // A different tag starts a fresh editor; a refresh of the same tag keeps what was typed.
  let shownUuid: string | null = null;
  $effect.pre(() => {
    const uuid = tag.uuid;
    if (shownUuid !== null && uuid !== shownUuid) untrack(closeEditor);
    shownUuid = uuid;
  });

  async function startEditing() {
    draft = tag.name;
    nameError = '';
    editing = true;
    await tick();
    field?.focus();
    field?.select();
  }

  function cancelEditing() {
    const wasWarned = renameMergeImpact !== null;
    closeEditor();
    if (wasWarned) oncancelrenamemerge?.();
  }

  function submitRename() {
    if (renaming || renameMergeImpact) return;
    const name = draft.trim();
    if (name === '' || name === tag.name) {
      editing = false;
      return;
    }
    if (normalizeTagName(name) === '') {
      nameError = $t('tags.nameRequired');
      return;
    }
    submittedName = name;
    onrename?.(name);
  }

  function typed(event: Event) {
    draft = clampTagNameInput(event);
    nameError = '';
    if (renameMergeImpact) oncancelrenamemerge?.();
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === 'Enter') {
      event.preventDefault();
      submitRename();
    } else if (event.key === 'Escape') {
      // The manager sits in a dialog that closes on Escape; this one only ends the edit.
      event.preventDefault();
      event.stopPropagation();
      cancelEditing();
    }
  }

  function confirmMerge() {
    if (submittedName !== null) onconfirmrenamemerge?.(submittedName);
  }
</script>

<div class="tag-panel">
  <header class="tag-panel-header">
    {#if editing}
      <div class="rename-editor">
        <label class="rename-label" for={fieldId}>{$t('tags.manager.detail.renameLabel')}</label>
        <div class="rename-row">
          <input
            id={fieldId}
            type="text"
            value={draft}
            disabled={renaming}
            aria-invalid={nameError ? 'true' : undefined}
            aria-describedby={nameError ? errorId : undefined}
            bind:this={field}
            oninput={typed}
            onkeydown={keydown}
          />
          <button
            type="button"
            class="btn btn-primary"
            disabled={renaming || renameMergeImpact !== null}
            onclick={submitRename}
          >
            {renaming ? $t('tags.manager.detail.renaming') : $t('tags.manager.detail.rename')}
          </button>
          <button type="button" class="btn btn-secondary" onclick={cancelEditing}>
            {$t('tags.manager.action.cancel')}
          </button>
        </div>
        {#if nameError}
          <p class="field-error" id={errorId} role="alert">{nameError}</p>
        {/if}
      </div>
    {:else}
      <h2 class="tag-panel-title">{tag.name}</h2>
      {#if tag.can_write}
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          title={$t('tags.manager.detail.renameTooltip')}
          disabled={busy !== null}
          onclick={startEditing}
        >
          {$t('tags.manager.detail.rename')}
        </button>
      {/if}
    {/if}
  </header>

  <ImpactConfirm
    impact={renameMergeImpact}
    title={$t('tags.manager.detail.mergeOnRenameTitle')}
    description={$t('tags.manager.detail.mergeOnRenameDescription')}
    confirmLabel={renaming
      ? $t('tags.manager.action.merging')
      : $t('tags.manager.detail.confirmMergeRename')}
    cancelLabel={$t('tags.manager.detail.keepEditing')}
    confirmDisabled={renaming}
    onconfirm={confirmMerge}
    oncancel={() => oncancelrenamemerge?.()}
  />

  <div class="facts">
    <div class="fact">
      <span class="fact-label">{$t('tags.manager.detail.usageLabel')}</span>
      <span class="fact-value">{$t('tags.manager.usage', { count: tag.usage_count })}</span>
    </div>
    <div class="fact">
      <span class="fact-label">{$t('tags.manager.detail.originLabel')}</span>
      <span class="fact-value">{$t(tagOriginKey(tag.source))}</span>
    </div>
  </div>

  {#if tag.ownership === 'system'}
    <p class="ownership-note">
      <Badge variant="info">{$t('tags.manager.sharedBadge')}</Badge>
      <span>{$t('tags.manager.detail.sharedHint')}</span>
    </p>
  {:else if tag.ownership === 'shared_with_me'}
    <p class="ownership-note">
      <Badge variant="default">{$t('tags.manager.sharedWithMeBadge')}</Badge>
      <span>{$t('tags.manager.detail.sharedWithMeHint')}</span>
    </p>
  {/if}

  <section class="files">
    <h3 class="section-title">{$t('tags.manager.detail.filesTitle')}</h3>
    {#if filesLoading}
      <div class="files-loading"><Spinner size="small" /></div>
    {:else if files.length === 0}
      <p class="tag-panel-hint">{$t('tags.manager.detail.noFiles')}</p>
    {:else}
      <ul class="touches-list">
        {#each files as file (file.uuid)}
          <li>
            <a
              class="touches-link"
              href={resolve('/files/[id]', { id: file.uuid })}
              title={file.display_title}
            >
              <span class="touches-title">{file.display_title}</span>
              {#if file.formatted_duration}
                <span class="touches-meta">{file.formatted_duration}</span>
              {/if}
            </a>
          </li>
        {/each}
      </ul>
      {#if fileTotal > files.length}
        <p class="tag-panel-hint">
          {$t('tags.manager.detail.moreFiles', { count: fileTotal - files.length })}
        </p>
      {/if}
    {/if}
  </section>

  <ImpactConfirm
    impact={deletePreview}
    loading={previewLoading}
    presentation="dialog"
    subject={tag.name}
    confirmLabel={$t('tags.manager.action.delete')}
    cancelLabel={$t('tags.manager.action.cancel')}
    confirmDisabled={busy !== null}
    onconfirm={() => onconfirmdelete?.()}
    oncancel={() => oncanceldelete?.()}
  />

  <div class="tag-panel-actions">
    {#if canShare}
      <button
        type="button"
        class="btn btn-secondary"
        title={$t('tags.manager.share.buttonTooltip')}
        disabled={busy !== null}
        onclick={() => onshare?.()}
      >
        {$t('tags.manager.share.button')}
      </button>
    {/if}
    {#if promotable}
      <button
        type="button"
        class="btn btn-secondary"
        title={$t('tags.manager.promote.description')}
        disabled={busy !== null}
        onclick={() => onpromote?.()}
      >
        {busy === 'promote'
          ? $t('tags.manager.action.promoting')
          : $t('tags.manager.action.promote')}
      </button>
    {/if}
    {#if tag.can_write}
      <button
        type="button"
        class="btn tag-danger-outline"
        title={$t('tags.manager.detail.deleteTooltip')}
        disabled={busy !== null}
        onclick={() => onpreviewdelete?.()}
      >
        {$t('tags.manager.action.delete')}
      </button>
    {/if}
  </div>
</div>

<style>
  .rename-editor {
    flex: 1;
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .rename-label,
  .fact-label {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .rename-row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .rename-row input {
    flex: 1 1 12rem;
    min-width: 0;
  }

  .field-error {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--error-text);
  }

  .facts {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-6);
  }

  .fact {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
  }

  .fact-value {
    font-size: var(--font-size-md);
  }

  .ownership-note {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .files {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .section-title {
    margin: 0;
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-semibold);
    color: var(--text-secondary);
  }

  .files-loading {
    display: flex;
    align-items: center;
  }

  .touches-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .touches-link {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--space-3);
    padding-block: var(--space-1-5);
    padding-inline: var(--space-2);
    border-radius: var(--radius-md);
    color: var(--text-color);
    text-decoration: none;
  }

  .touches-link:hover {
    background: var(--hover-color);
  }

  .touches-link:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
  }

  .touches-title {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .touches-meta {
    flex-shrink: 0;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }
</style>
