<script lang="ts">
  import './upload-shared.css';
  import VoiceprintConsentRow from '$components/privacy/VoiceprintConsentRow.svelte';
  import { t } from '$stores/locale';

  /** The uploader states the speakers agreed to voice identification (recorded, not verified). */
  export let voiceprintConsent = false;
</script>

<div class="step-speakers">
  <p class="step-hint">{$t('uploader.speakersHint')}</p>

  <VoiceprintConsentRow bind:checked={voiceprintConsent} />
</div>

<style>
  .step-speakers { display: flex; flex-direction: column; gap: var(--space-3); }
</style>
