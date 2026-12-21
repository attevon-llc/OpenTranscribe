<!--
  AsrEngineSettings.svelte - the ASR engine picker (#366): Whisper (the default), Auto or Parakeet.

  One radio group that saves on change. Where the engine backend is not active (the Python path
  runs one pinned Whisper model) the choice would do nothing, so the group is disabled and the
  note says why. The language and timing trade-off is one line under each option.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import {
    getTranscriptionSettings,
    updateTranscriptionSettings,
    type AsrFamily,
    type TranscriptionSettings,
  } from '$lib/api/transcriptionSettings';
  import { ASR_FAMILY_OPTIONS, pickerState } from '$lib/settings/asrFamily';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import SettingsCard from './transcription/SettingsCard.svelte';

  let settings: TranscriptionSettings | null = null;
  let selected: AsrFamily = 'whisper';
  let saving = false;

  $: state = pickerState(settings, saving);

  onMount(async () => {
    try {
      settings = await getTranscriptionSettings();
      selected = settings.asr_family;
    } catch {
      toastStore.error($t('settings.transcription.loadFailed'));
    }
  });

  async function choose(family: AsrFamily) {
    const previous = selected;
    selected = family;
    saving = true;
    try {
      settings = await updateTranscriptionSettings({ asr_family: family });
      selected = settings.asr_family;
    } catch {
      selected = previous;
      toastStore.error($t('settings.asrEngine.saveFailed'));
    } finally {
      saving = false;
    }
  }
</script>

<SettingsCard
  title={$t('settings.asrEngine.title')}
  description={$t('settings.asrEngine.description')}
>
  <fieldset class="engine-picker" disabled={state.disabled} data-testid="asr-engine-picker">
    <legend class="sr-only">{$t('settings.asrEngine.title')}</legend>
    {#each ASR_FAMILY_OPTIONS as option (option.id)}
      <label class="choice">
        <input
          type="radio"
          name="asr-family"
          value={option.id}
          checked={selected === option.id}
          on:change={() => choose(option.id)}
        />
        <span class="choice-text">
          <span class="choice-label">{$t(option.labelKey)}</span>
          <span class="choice-hint">{$t(option.hintKey)}</span>
        </span>
      </label>
    {/each}
  </fieldset>
  {#if state.showInactiveNote}
    <p class="inactive-note" role="note" data-testid="asr-engine-inactive">
      {$t('settings.asrEngine.inactive')}
    </p>
  {/if}
</SettingsCard>

<style>
  .engine-picker {
    display: grid;
    gap: var(--space-2-5);
    margin: 0;
    padding: 0;
    border: none;
    min-width: 0;
  }
  .choice {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2-5);
    cursor: pointer;
  }
  .choice-text {
    display: grid;
    gap: var(--space-0-5);
    min-width: 0;
  }
  .choice-label {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }
  .choice-hint,
  .inactive-note {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }
  .inactive-note {
    margin: var(--space-3) 0 0;
  }
  fieldset:disabled .choice {
    cursor: not-allowed;
    opacity: 0.7;
  }
</style>
