<!--
  SearchChunkingSettings.svelte — the transcript chunk size and overlap (`search.chunk_*`).

  Admin-editable, no restart. A change only applies to files indexed afterwards, so the page says
  so at rest, and "Save and reindex" saves and asks the parent to start the reindex.
-->
<script lang="ts">
  import { createEventDispatcher, onMount } from 'svelte';
  import axiosInstance from '$lib/axios';
  import type { components } from '$lib/api/generated/openapi';
  import { t } from '$stores/locale';
  import { toastStore } from '$stores/toast';
  import { getErrorMessage } from '$lib/utils/apiError';

  type Chunking = components['schemas']['SearchChunkingSettings'];

  /** True while a reindex runs, so a second one cannot be started from here. */
  export let reindexing = false;

  const dispatch = createEventDispatcher<{ saved: void; reindex: void }>();

  let limits: Chunking | null = null;
  let target = 200;
  let overlap = 40;
  let savedTarget = 200;
  let savedOverlap = 40;
  let saving = false;

  $: valid =
    limits !== null &&
    Number.isInteger(target) &&
    Number.isInteger(overlap) &&
    target >= limits.target_words_min &&
    target <= limits.target_words_max &&
    overlap >= limits.overlap_words_min &&
    overlap <= limits.overlap_words_max &&
    overlap < target;
  $: hasChanges = target !== savedTarget || overlap !== savedOverlap;

  function apply(settings: Chunking) {
    limits = settings;
    target = savedTarget = settings.target_words;
    overlap = savedOverlap = settings.overlap_words;
  }

  onMount(async () => {
    try {
      apply((await axiosInstance.get<Chunking>('/search/chunking')).data);
    } catch (err: unknown) {
      console.error('Error loading chunking settings:', err);
      toastStore.error($t('settings.search.chunkingLoadFailed'));
    }
  });

  async function save(thenReindex: boolean) {
    saving = true;
    try {
      const res = await axiosInstance.put<Chunking>('/search/chunking', {
        target_words: target,
        overlap_words: overlap,
      });
      apply(res.data);
      toastStore.success($t('settings.search.chunkingSaved'));
      dispatch('saved');
      if (thenReindex) dispatch('reindex');
    } catch (err: unknown) {
      console.error('Error saving chunking settings:', err);
      toastStore.error(getErrorMessage(err, $t('settings.search.chunkingSaveFailed')));
    } finally {
      saving = false;
    }
  }

  function reset() {
    if (!limits) return;
    target = limits.default_target_words;
    overlap = limits.default_overlap_words;
  }
</script>

{#if limits}
  <div class="chunking-settings" data-testid="chunking-settings">
    <h5 class="chunking-title">{$t('settings.search.chunkingTitle')}</h5>
    <div class="chunking-fields">
      <label class="inline-input" for="chunk-target-words">
        <span class="input-label">{$t('settings.search.chunkTargetLabel')}</span>
        <input
          id="chunk-target-words"
          type="number"
          bind:value={target}
          min={limits.target_words_min}
          max={limits.target_words_max}
          class="form-input number-input"
          aria-describedby="chunking-help"
        />
      </label>
      <label class="inline-input" for="chunk-overlap-words">
        <span class="input-label">{$t('settings.search.chunkOverlapLabel')}</span>
        <input
          id="chunk-overlap-words"
          type="number"
          bind:value={overlap}
          min={limits.overlap_words_min}
          max={limits.overlap_words_max}
          class="form-input number-input"
          aria-describedby="chunking-help"
        />
      </label>
      <div class="button-row">
        <button type="button" class="btn btn-secondary btn-sm" on:click={reset} disabled={saving}>
          {$t('settings.retry.reset')}
        </button>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          on:click={() => save(false)}
          disabled={saving || !hasChanges || !valid}
        >
          {saving ? $t('settings.retry.saving') : $t('common.save')}
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          on:click={() => save(true)}
          disabled={saving || !hasChanges || !valid || reindexing}
        >
          {$t('settings.search.chunkingSaveAndReindex')}
        </button>
      </div>
    </div>
    <p id="chunking-help" class="help-text">
      {$t('settings.search.chunkingHelp', {
        targetMin: limits.target_words_min,
        targetMax: limits.target_words_max,
        overlapMax: limits.overlap_words_max,
      })}
    </p>
    {#if !valid}
      <p class="help-text invalid" role="alert">{$t('settings.search.chunkingInvalid')}</p>
    {/if}
  </div>
{/if}

<style>
  .chunking-settings {
    margin: 0 0 var(--space-3);
  }

  .chunking-title {
    margin: 0 0 var(--space-2);
    font-size: var(--settings-text-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .chunking-fields {
    display: flex;
    align-items: center;
    gap: var(--space-4);
    flex-wrap: wrap;
  }

  .inline-input {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .input-label {
    font-size: var(--settings-text-size);
    color: var(--text-color);
  }

  .form-input {
    padding: var(--space-1-5) var(--space-2);
    font-size: var(--settings-text-size);
  }

  .number-input {
    width: 80px;
    text-align: center;
  }

  .button-row {
    display: flex;
    gap: var(--space-2);
  }

  .help-text {
    margin: var(--space-2) 0 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .help-text.invalid {
    color: var(--error-color);
  }

  @media (max-width: 768px) {
    .button-row {
      width: 100%;
      flex-direction: column;
    }

    .button-row .btn,
    .number-input {
      min-height: 44px;
    }
  }
</style>
