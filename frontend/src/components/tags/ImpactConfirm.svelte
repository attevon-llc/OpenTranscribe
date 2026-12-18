<!--
  The "this will touch N files" step in front of a destructive tag change: a merge, a delete, or a
  rename that folds into an existing tag. The server has already counted the files (`TagImpact`);
  this only shows the figures and asks.

  `presentation="panel"` draws a warning panel in place; `"dialog"` asks in a confirmation dialog.
  `impact` null means nothing is pending. A dialog is keyed on the impact object itself, so a fresh
  preview with the same figures asks again after the person dismissed the last one.
-->
<script lang="ts">
  import './tag-panels.css';
  import { t } from '$stores/app/locale';
  import type { TagImpact } from '$lib/types/tag';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import Spinner from '$components/ui/Spinner.svelte';

  interface Props {
    impact: TagImpact | null;
    /** The preview request is still running. */
    loading?: boolean;
    presentation?: 'panel' | 'dialog';
    /** Panel heading. */
    title?: string;
    /** One line under the panel heading. */
    description?: string;
    /** Names shown in the dialog's question. */
    subject?: string;
    confirmLabel: string;
    cancelLabel: string;
    confirmDisabled?: boolean;
    cancelDisabled?: boolean;
    onconfirm: () => void;
    oncancel: () => void;
  }

  const {
    impact,
    loading = false,
    presentation = 'panel',
    title,
    description,
    subject = '',
    confirmLabel,
    cancelLabel,
    confirmDisabled = false,
    cancelDisabled = false,
    onconfirm,
    oncancel,
  }: Props = $props();

  // A writable derived: the dialog closes itself on Cancel and Delete, and every new impact
  // object re-arms it, even when the parent never passed null in between.
  let open = $derived(impact !== null);

  function answer(confirmed: boolean) {
    if (!confirmed) oncancel();
    else if (!confirmDisabled) onconfirm();
  }
</script>

{#if loading}
  <div class="impact-loading">
    <Spinner size="small" />
    <span>{$t('tags.manager.impact.loading')}</span>
  </div>
{/if}

{#if presentation === 'panel' && impact}
  <section class="impact-panel">
    <h3>{title ?? $t('tags.manager.impact.title')}</h3>
    {#if description}
      <p>{description}</p>
    {/if}
    <div class="impact-counts">
      <span>{$t('tags.manager.impact.accessible', { count: impact.accessible_file_count })}</span>
      <span>{$t('tags.manager.impact.total', { count: impact.total_file_count })}</span>
    </div>
    <p class="tag-panel-hint">
      {$t('tags.manager.impact.totalNote', { count: impact.total_file_count })}
    </p>
    <div class="tag-panel-actions">
      <button type="button" class="btn btn-danger" disabled={confirmDisabled} onclick={onconfirm}>
        {confirmLabel}
      </button>
      <button type="button" class="btn btn-secondary" disabled={cancelDisabled} onclick={oncancel}>
        {cancelLabel}
      </button>
    </div>
  </section>
{:else if presentation === 'dialog'}
  <ConfirmationModal
    bind:isOpen={open}
    variant="danger"
    title={$t('tags.manager.impact.title')}
    message={impact
      ? $t('tags.manager.impact.deleteMessage', {
          name: subject,
          accessible: impact.accessible_file_count,
          total: impact.total_file_count,
        })
      : ''}
    confirmText={confirmLabel}
    cancelText={cancelLabel}
    on:confirm={() => answer(true)}
    on:cancel={() => answer(false)}
    on:close={() => answer(false)}
  />
{/if}

<style>
  .impact-loading {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .impact-panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-3);
    border: 1px solid var(--warning-border);
    border-radius: var(--radius-lg);
    background: var(--warning-bg);
  }

  .impact-panel h3,
  .impact-panel p {
    margin: 0;
  }

  .impact-panel h3 {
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
</style>
