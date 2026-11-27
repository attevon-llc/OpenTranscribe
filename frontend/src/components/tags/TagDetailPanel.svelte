<script context="module" lang="ts">
  let instanceCount = 0;
</script>

<script lang="ts">
  import { createEventDispatcher, tick } from 'svelte';
  import { resolve } from '$app/paths';
  import { t } from '$stores/locale';
  import { createConfirmDialog } from '$lib/confirmDialog';
  import { clampTagNameInput, normalizeTagName } from '$lib/utils/tagName';
  import type { TagImpact, TaggedFile } from '$lib/types/tag';
  import ConfirmationModal from '$components/ConfirmationModal.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { tagOriginKey, type TagListEntry } from './TagList.svelte';

  export let tag: TagListEntry;
  export let busy: 'rename' | 'delete' | 'promote' | null = null;
  /** Whether the caller may publish a tag into the shared vocabulary. */
  export let canPromote = false;
  export let files: TaggedFile[] = [];
  export let fileTotal = 0;
  export let filesLoading = false;
  export let previewLoading = false;
  export let deletePreview: TagImpact | null = null;
  /** Set when a rename would fold this tag into an existing one and needs confirming. */
  export let renameMergeImpact: TagImpact | null = null;

  const dispatch = createEventDispatcher<{
    rename: { name: string };
    confirmRenameMerge: { name: string };
    cancelRenameMerge: void;
    previewDelete: void;
    confirmDelete: void;
    cancelDelete: void;
    promote: void;
    share: void;
  }>();

  instanceCount += 1;
  const fieldId = `tag-rename-${instanceCount}`;
  const errorId = `tag-rename-error-${instanceCount}`;

  let editing = false;
  let draft = tag.name;
  let nameError = '';
  /** The name the last rename request carried; the merge warning is about this one. */
  let submittedName: string | null = null;
  let shownUuid = tag.uuid;
  let field: HTMLInputElement | undefined;

  const confirmDialog = createConfirmDialog();
  const { isOpen, title, message, confirmText, cancelText, variant } = confirmDialog;

  $: canWrite = tag.can_write;
  $: canShare = canWrite && tag.ownership !== 'system';
  $: promotable = canPromote && tag.ownership === 'mine';
  $: renaming = busy === 'rename';

  function resetEditor() {
    editing = false;
    draft = tag.name;
    nameError = '';
    submittedName = null;
  }

  // A different tag starts a fresh editor; a refresh of the same one keeps what was typed.
  function followTag(uuid: string) {
    if (uuid === shownUuid) return;
    shownUuid = uuid;
    resetEditor();
  }
  $: followTag(tag.uuid);
  $: if (!editing) draft = tag.name;

  async function startEditing() {
    draft = tag.name;
    nameError = '';
    editing = true;
    await tick();
    field?.focus();
    field?.select();
  }

  function cancelEditing() {
    const warned = renameMergeImpact !== null;
    resetEditor();
    if (warned) dispatch('cancelRenameMerge');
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
    dispatch('rename', { name });
  }

  function onInput(event: Event) {
    draft = clampTagNameInput(event);
    nameError = '';
    if (renameMergeImpact) dispatch('cancelRenameMerge');
  }

  function onKeydown(event: KeyboardEvent) {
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

  function confirmRenameMerge() {
    if (submittedName !== null && !renaming) {
      dispatch('confirmRenameMerge', { name: submittedName });
    }
  }

  // Keyed on the preview alone: a fresh object with the same figures must reopen the dialog.
  function syncDeleteDialog(preview: TagImpact | null) {
    if (!preview) {
      isOpen.set(false);
      return;
    }
    confirmDialog.request(
      $t('tags.manager.impact.title'),
      $t('tags.manager.impact.deleteMessage', {
        name: tag.name,
        accessible: preview.accessible_file_count,
        total: preview.total_file_count,
      }),
      () => {
        if (busy === null) dispatch('confirmDelete');
      },
      {
        confirmText: $t('tags.manager.action.delete'),
        cancelText: $t('tags.manager.action.cancel'),
        variant: 'danger',
        onCancel: () => dispatch('cancelDelete'),
      }
    );
  }
  $: syncDeleteDialog(deletePreview);
</script>

<div class="tag-detail">
  <header class="detail-header">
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
            on:input={onInput}
            on:keydown={onKeydown}
          />
          <button
            type="button"
            class="btn btn-primary"
            disabled={renaming || renameMergeImpact !== null}
            on:click={submitRename}
          >
            {renaming ? $t('tags.manager.detail.renaming') : $t('tags.manager.detail.rename')}
          </button>
          <button type="button" class="btn btn-secondary" on:click={cancelEditing}>
            {$t('tags.manager.action.cancel')}
          </button>
        </div>
        {#if nameError}
          <p class="field-error" id={errorId} role="alert">{nameError}</p>
        {/if}
      </div>
    {:else}
      <h2 class="tag-title">{tag.name}</h2>
      {#if canWrite}
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          title={$t('tags.manager.detail.renameTooltip')}
          disabled={busy !== null}
          on:click={startEditing}
        >
          {$t('tags.manager.detail.rename')}
        </button>
      {/if}
    {/if}
  </header>

  {#if renameMergeImpact}
    <section class="merge-warning">
      <h3>{$t('tags.manager.detail.mergeOnRenameTitle')}</h3>
      <p>{$t('tags.manager.detail.mergeOnRenameDescription')}</p>
      <div class="impact-counts">
        <span>
          {$t('tags.manager.impact.accessible', { count: renameMergeImpact.accessible_file_count })}
        </span>
        <span>{$t('tags.manager.impact.total', { count: renameMergeImpact.total_file_count })}</span>
      </div>
      <p class="impact-note">
        {$t('tags.manager.impact.totalNote', { count: renameMergeImpact.total_file_count })}
      </p>
      <div class="warning-actions">
        <button
          type="button"
          class="btn btn-danger"
          disabled={renaming}
          on:click={confirmRenameMerge}
        >
          {renaming
            ? $t('tags.manager.action.merging')
            : $t('tags.manager.detail.confirmMergeRename')}
        </button>
        <button type="button" class="btn btn-secondary" on:click={() => dispatch('cancelRenameMerge')}>
          {$t('tags.manager.detail.keepEditing')}
        </button>
      </div>
    </section>
  {/if}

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
      <p class="muted">{$t('tags.manager.detail.noFiles')}</p>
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
        <p class="muted">
          {$t('tags.manager.detail.moreFiles', { count: fileTotal - files.length })}
        </p>
      {/if}
    {/if}
  </section>

  {#if previewLoading}
    <div class="preview-loading">
      <Spinner size="small" />
      <span>{$t('tags.manager.impact.loading')}</span>
    </div>
  {/if}

  <div class="actions">
    {#if canShare}
      <button
        type="button"
        class="btn btn-secondary"
        title={$t('tags.manager.share.buttonTooltip')}
        disabled={busy !== null}
        on:click={() => dispatch('share')}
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
        on:click={() => dispatch('promote')}
      >
        {busy === 'promote' ? $t('tags.manager.action.promoting') : $t('tags.manager.action.promote')}
      </button>
    {/if}
    {#if canWrite}
      <button
        type="button"
        class="btn danger-outline"
        title={$t('tags.manager.detail.deleteTooltip')}
        disabled={busy !== null}
        on:click={() => dispatch('previewDelete')}
      >
        {$t('tags.manager.action.delete')}
      </button>
    {/if}
  </div>
</div>

<ConfirmationModal
  bind:isOpen={$isOpen}
  title={$title}
  message={$message}
  confirmText={$confirmText}
  cancelText={$cancelText}
  variant={$variant}
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>

<style>
  .tag-detail {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    color: var(--text-color);
  }

  .detail-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
  }

  .tag-title {
    margin: 0;
    font-size: var(--font-size-lg);
    font-weight: var(--font-weight-semibold);
    overflow-wrap: anywhere;
  }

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

  .merge-warning {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-3);
    border: 1px solid var(--warning-border);
    border-radius: var(--radius-lg);
    background: var(--warning-bg);
  }

  .merge-warning h3,
  .merge-warning p {
    margin: 0;
  }

  .merge-warning h3 {
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
    color: var(--warning-text);
  }

  .impact-counts {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
    font-weight: var(--font-weight-medium);
  }

  .impact-note,
  .muted {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .warning-actions,
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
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

  .files-loading,
  .preview-loading {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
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

  .danger-outline {
    border: 1px solid var(--error-border);
    background: transparent;
    color: var(--error-text);
  }

  .danger-outline:hover:not(:disabled) {
    background: rgba(var(--error-color-rgb), 0.08);
  }
</style>
