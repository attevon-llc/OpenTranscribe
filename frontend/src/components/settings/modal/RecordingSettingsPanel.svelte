<script lang="ts">
  import FormField from '$components/ui/FormField.svelte';
  import { t } from '$stores/locale';
  import type { RecordingForm } from '$lib/settings/recordingForm';

  /** The modal's recording form (state and load, save, reset). */
  export let form: RecordingForm;
</script>

<form on:submit|preventDefault={form.save} class="settings-form">
  <FormField
    id="maxRecordingDuration"
    label={$t('settings.recording.maxDuration')}
    hint={$t('settings.recording.durationRange')}
    let:describedby
  >
    <input
      type="number"
      id="maxRecordingDuration"
      aria-describedby={describedby}
      class="form-control"
      bind:value={$form.maxDuration}
      on:input={form.markChanged}
      min="15"
      max="480"
      required
    />
  </FormField>

  <FormField
    id="recordingQuality"
    label={$t('settings.recording.quality')}
    hint={$t('settings.recording.qualityHelp')}
    let:describedby
  >
    <select
      id="recordingQuality"
      aria-describedby={describedby}
      class="form-control"
      bind:value={$form.quality}
      on:change={form.markChanged}
    >
      <option value="standard">{$t('settings.recording.qualityStandard')}</option>
      <option value="high">{$t('settings.recording.qualityHigh')}</option>
      <option value="maximum">{$t('settings.recording.qualityMaximum')}</option>
    </select>
  </FormField>

  <div class="form-field">
    <label class="checkbox-label">
      <input type="checkbox" bind:checked={$form.autoStop} on:change={form.markChanged} />
      <span>{$t('settings.recording.autoStop')}</span>
    </label>
    <small class="form-text">{$t('settings.recording.autoStopHelp')}</small>
  </div>

  <div class="form-actions">
    <button type="button" class="btn btn-secondary" on:click={form.reset} disabled={$form.loading}>
      {$t('common.resetToDefaults')}
    </button>

    <button type="submit" class="btn btn-primary" disabled={!$form.changed || $form.loading}>
      {$form.loading ? $t('common.saving') : $t('common.saveSettings')}
    </button>
  </div>
</form>

<style>
  .settings-form {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .form-control {
    padding: var(--space-2) var(--space-2-5);
    font-size: var(--font-size-sm);
  }

  .form-control:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .form-text {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    margin-top: var(--space-0-5);
  }

  .checkbox-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    cursor: pointer;
    font-weight: normal;
    font-size: var(--font-size-sm);
  }

  .checkbox-label input[type='checkbox'] {
    cursor: pointer;
  }

  .form-actions {
    display: flex;
    gap: var(--space-3);
    margin-top: var(--space-3);
    justify-content: flex-end;
  }

  .btn {
    padding: var(--space-2-5) var(--space-5);
    border-radius: var(--radius-xl);
    border: none;
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .btn-primary {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    box-shadow: var(--shadow-primary);
  }

  .btn-primary:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .btn-primary:hover:not(:disabled) {
    background-color: var(--primary-color);
    transform: scale(1.02);
    box-shadow: var(--shadow-primary-hover);
  }

  .btn-primary:active:not(:disabled) {
    transform: scale(1);
  }

  .btn-secondary {
    background-color: var(--surface-color);
    color: var(--text-color);
    border: 1px solid var(--border-color);
  }

  .btn-secondary:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .form-actions .btn-secondary {
    margin-inline-end: auto;
  }

  .btn-secondary:hover:not(:disabled) {
    background-color: var(--button-hover);
    transform: scale(1.02);
    box-shadow: var(--shadow-hover);
  }

  .btn-secondary:active:not(:disabled) {
    transform: scale(1);
  }

  @media (max-width: 768px) {
    .form-actions {
      flex-direction: column-reverse;
    }

    .form-actions .btn {
      width: 100%;
      min-height: 44px;
      text-align: center;
    }

    .form-actions .btn-secondary {
      margin-inline-end: 0;
    }
  }
</style>
