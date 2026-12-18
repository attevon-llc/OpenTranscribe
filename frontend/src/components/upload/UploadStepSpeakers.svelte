<script lang="ts">
  import './upload-shared.css';
  import VoiceprintConsentRow from '$components/privacy/VoiceprintConsentRow.svelte';
  import UploadConsentNotice from './UploadConsentNotice.svelte';
  import type { ConsentNoticeRef } from '$lib/services/upload/types';
  import { t } from '$stores/app/locale';

  /** The uploader states the speakers agreed to voice identification (recorded, not verified). */
  export let voiceprintConsent = false;
  /** The notice shown with the statement while the deployment requires upload consent. */
  export let voiceprintConsentNotice: ConsentNoticeRef | null = null;
</script>

<div class="step-speakers">
  <p class="step-hint">{$t('uploader.speakersHint')}</p>

  <UploadConsentNotice bind:notice={voiceprintConsentNotice} />
  <VoiceprintConsentRow bind:checked={voiceprintConsent} />
</div>

<style>
  .step-speakers {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
</style>
