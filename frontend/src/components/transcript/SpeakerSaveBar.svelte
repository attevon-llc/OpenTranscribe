<script lang="ts">
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { t } from '$stores/locale';
  import { RENAME_PROPAGATION_TIMEOUT_MS } from '$lib/api/speakerClusters';

  export let speakerNamesChanged = false;
  export let savingSpeakers = false;

  const dispatch = createEventDispatcher();

  // Rename-propagation progress. The panel is normally a thin
  // presentational child (no API calls, no stores-as-state, see this folder's
  // CLAUDE.md) but the digest-regeneration a rename triggers server-side
  // finishes on its own schedule with no request/response the coordinator can
  // hand down as a prop, only a WebSocket completion event
  // (`speaker_rename_propagation` -> `speaker-rename-propagation` window
  // event, `$stores/websocket/websocket`). Listening for it here, scoped to "did I just
  // save", is the narrow exception rather than threading a new prop through
  // TranscriptDisplay for a purely informational status line.
  let propagationPending = false;
  let propagationTimer: ReturnType<typeof setTimeout> | undefined;
  let wasSaving = savingSpeakers;

  // The transition check and the bookkeeping assignment must share ONE
  // reactive block: a separate `$: wasSaving = savingSpeakers` block would be
  // ordered by Svelte's dependency sort to run BEFORE this one (this block
  // reads `wasSaving`), so the "previous" value would already have been
  // overwritten with the current one by the time the comparison ran.
  function trackSaveCompletion(saving: boolean) {
    if (wasSaving && !saving) {
      // The save request just completed: the backend has committed the
      // rename and queued digest regeneration in the background by now.
      propagationPending = true;
      clearTimeout(propagationTimer);
      propagationTimer = setTimeout(() => {
        propagationPending = false;
      }, RENAME_PROPAGATION_TIMEOUT_MS);
    }
    wasSaving = saving;
  }

  $: trackSaveCompletion(savingSpeakers);

  function handleRenamePropagation(): void {
    propagationPending = false;
    clearTimeout(propagationTimer);
  }

  onMount(() => {
    window.addEventListener('speaker-rename-propagation', handleRenamePropagation);
  });

  onDestroy(() => {
    window.removeEventListener('speaker-rename-propagation', handleRenamePropagation);
    clearTimeout(propagationTimer);
  });
</script>

<button
  class="save-speakers-button"
  on:click={() => dispatch('saveSpeakerNames')}
  disabled={savingSpeakers || !speakerNamesChanged}
  title={speakerNamesChanged
    ? $t('transcript.saveSpeakerNamesTitle')
    : $t('transcript.noChangesToSave')}
>
  {#if savingSpeakers}
    <Spinner size="inline" color="currentColor" />
    {$t('common.saving')}
  {:else}
    {$t('transcript.saveSpeakerNames')}
  {/if}
</button>
{#if propagationPending}
  <span
    class="propagation-pending"
    data-testid="rename-propagation-pending"
    title={$t('speakers.renamePropagationPending')}
  >
    <span class="propagation-pending-spinner" aria-hidden="true"></span>
    {$t('speakers.renamePropagationPending')}
  </span>
{/if}

<style>
  .save-speakers-button {
    margin-top: var(--space-4);
    padding: var(--space-2-5) var(--space-5);
    background: var(--primary-color);
    color: var(--text-on-solid);
    border: none;
    border-radius: var(--radius-xl);
    font-size: var(--font-size-ui);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    box-shadow: var(--shadow-primary);
  }

  .save-speakers-button:hover {
    background: var(--primary-color);
    transform: scale(1.02);
    box-shadow: var(--shadow-primary-hover);
  }

  .save-speakers-button:active {
    transform: scale(1);
  }

  .save-speakers-button:disabled {
    background: var(--disabled-background);
    color: var(--disabled-color);
    cursor: not-allowed;
    transform: none;
    box-shadow: none;
  }

  .save-speakers-button:disabled:hover {
    background: var(--disabled-background);
    transform: none;
    box-shadow: none;
  }

  .propagation-pending {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    margin-inline-start: var(--space-3);
    padding: var(--space-1) var(--space-2-5);
    border-radius: var(--radius-pill);
    background-color: rgba(var(--primary-color-rgb), 0.1);
    color: var(--primary-on-surface);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
  }

  .propagation-pending-spinner {
    width: 0.8rem;
    height: 0.8rem;
    border: 2px solid rgba(var(--primary-color-rgb), 0.3);
    border-top-color: var(--primary-color);
    border-radius: var(--radius-round);
    animation: propagation-pending-spin 0.7s linear infinite;
  }

  @keyframes propagation-pending-spin {
    to {
      transform: rotate(360deg);
    }
  }
</style>
