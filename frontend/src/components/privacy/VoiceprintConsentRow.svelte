<!--
  VoiceprintConsentRow.svelte — the "speakers agreed to voice identification" statement.

  One control for both recorders: the upload flow (`UploadStepSpeakers`) and a live session
  (`LiveSetupCard`). Its wording records a STATEMENT by the person recording and must never
  claim consent was verified (pinned in `UploadStepSpeakers.voiceprintConsent.test.ts`).
-->
<script lang="ts">
  import './../upload/upload-shared.css';
  import { t } from '$stores/app/locale';

  export let checked = false;
</script>

<label class="consent-row" for="voiceprint-consent">
  <input id="voiceprint-consent" type="checkbox" bind:checked data-testid="voiceprint-consent" />
  <span class="consent-text">
    {$t('uploader.voiceprintConsent.label')}
    <span class="stacked-field-hint">{$t('uploader.voiceprintConsent.hint')}</span>
  </span>
</label>

<style>
  .consent-row {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2-5);
    padding: var(--space-2-5) var(--space-3);
    cursor: pointer;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
  }
  .consent-row input[type='checkbox'] {
    margin-top: var(--space-1);
    flex-shrink: 0;
  }
  .consent-text {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }
</style>
