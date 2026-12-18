<script lang="ts">
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { onMount, createEventDispatcher } from 'svelte';
  import {
    getTranscriptionSettings,
    updateTranscriptionSettings,
    resetTranscriptionSettings,
    getTranscriptionSystemDefaults,
    type DiarizationSource,
    type TranscriptionSettings,
    type TranscriptionSettingsUpdate,
    type TranscriptionSystemDefaults,
  } from '$lib/api/transcriptionSettings';
  import { ASRSettingsApi } from '$lib/api/asrSettings';
  import { getPipelineView, type PipelineView } from '$lib/api/pipeline';
  import { capabilities, isCapabilityEnabled } from '$stores/app/capabilities';
  import {
    diarizerChoices,
    savedProviderRows,
    type DiarizerChoice,
    type SavedProviderRow,
  } from '$lib/settings/asrCapabilities';
  import { speakerSaveErrorKey } from '$lib/settings/pipelineIssues';
  import { toastStore } from '$stores/app/toast';
  import { t } from '$stores/app/locale';
  import FormActions from './transcription/FormActions.svelte';
  import SpeakerDetectionProviderCard from './SpeakerDetectionProviderCard.svelte';
  import './transcription/formLayout.css';
  import './transcription/formControls.css';

  const dispatch = createEventDispatcher();

  let diarizationSource: DiarizationSource = 'provider';
  let diarizationAsrConfigUuid: string | null = null;
  let originalDiarizationSource: DiarizationSource = 'provider';
  let originalDiarizationAsrConfigUuid: string | null = null;

  // Deployment-owned: hidden here, and the server ignores writes to it.
  $: diarizationSourceEnabled = isCapabilityEnabled(
    $capabilities,
    'transcription.diarization_source'
  );
  // The key routes 404 unless the deployment lets users bring their own provider keys.
  $: pyannoteKeyEnabled = isCapabilityEnabled($capabilities, 'asr.user_providers');

  // How the next recording would be processed, for the notices on the source card. Optional:
  // the form works without it, so a failed load shows nothing rather than an error.
  let pipeline: PipelineView | null = null;
  let choices: DiarizerChoice[] = [];
  let saved: SavedProviderRow[] = [];
  $: sourceLocked = !diarizationSourceEnabled || pipeline?.diarization_source_locked === true;

  let systemDefaults: TranscriptionSystemDefaults | null = null;
  let loading = true;
  let saving = false;
  let resetting = false;

  $: settingsChanged =
    diarizationSource !== originalDiarizationSource ||
    (diarizationSource === 'asr_config' &&
      diarizationAsrConfigUuid !== originalDiarizationAsrConfigUuid);

  $: dispatch('change', { hasChanges: settingsChanged });

  onMount(() => {
    void Promise.all([loadSettings(), loadSystemDefaults(), loadPipeline(), loadChoices()]);
  });

  async function loadPipeline() {
    try {
      pipeline = await getPipelineView();
    } catch (err) {
      console.error('Failed to load the processing pipeline:', err);
      pipeline = null;
    }
  }

  // Saved configs that can serve as the speaker detector. Needs the same capability as
  // bringing your own provider keys; without it the option is not offered at all.
  async function loadChoices() {
    if (!pyannoteKeyEnabled) return;
    try {
      const [settings, catalog] = await Promise.all([
        ASRSettingsApi.getSettings(),
        ASRSettingsApi.getProviders(),
      ]);
      saved = savedProviderRows(
        settings.configurations,
        settings.shared_configurations,
        catalog.providers,
        settings.active_configuration_uuid ?? null
      );
      choices = diarizerChoices(
        settings.configurations,
        settings.shared_configurations,
        catalog.providers,
        settings.active_configuration_uuid ?? null
      );
    } catch (err) {
      console.error('Failed to load the saved ASR providers:', err);
      choices = [];
      saved = [];
    }
  }

  async function loadSettings() {
    loading = true;
    try {
      applySettings(await getTranscriptionSettings());
    } catch (err) {
      console.error('Failed to load transcription settings:', err);
      toastStore.error($t('settings.speakerIdentification.loadFailed'));
    } finally {
      loading = false;
    }
  }

  async function loadSystemDefaults() {
    try {
      systemDefaults = await getTranscriptionSystemDefaults();
    } catch (err) {
      console.error('Failed to load system defaults:', err);
    }
  }

  function applySettings(settings: TranscriptionSettings) {
    // The reset response omits diarization_source, so fall back to the server default.
    diarizationSource = originalDiarizationSource =
      settings.diarization_source ?? systemDefaults?.diarization_source_default ?? 'provider';
    diarizationAsrConfigUuid = originalDiarizationAsrConfigUuid =
      settings.diarization_asr_config_uuid ?? null;
  }

  async function saveSettings() {
    saving = true;
    try {
      const update: TranscriptionSettingsUpdate = {};
      if (diarizationSourceEnabled) {
        update.diarization_source = diarizationSource;
        if (diarizationSource === 'asr_config') {
          update.diarization_asr_config_uuid = diarizationAsrConfigUuid;
        }
      }
      applySettings(await updateTranscriptionSettings(update));
      toastStore.success($t('settings.speakerIdentification.saved'));
      dispatch('save');
      void loadPipeline();
    } catch (err) {
      console.error('Failed to save transcription settings:', err);
      // 409: the server refuses a choice that cannot run and names why in `detail.code`.
      toastStore.error($t(speakerSaveErrorKey(err) ?? 'settings.speakerIdentification.saveFailed'));
    } finally {
      saving = false;
    }
  }

  // Removing the key can switch the saved source back; re-read only the source.
  async function reloadSource() {
    try {
      const settings = await getTranscriptionSettings();
      diarizationSource = originalDiarizationSource = settings.diarization_source ?? 'provider';
      diarizationAsrConfigUuid = originalDiarizationAsrConfigUuid =
        settings.diarization_asr_config_uuid ?? null;
    } catch (err) {
      console.error('Failed to reload the speaker detection source:', err);
    }
  }

  async function resetToDefaults() {
    resetting = true;
    try {
      const response = await resetTranscriptionSettings('speakers');
      applySettings(response.default_settings);
      toastStore.success($t('settings.speakerIdentification.resetSuccess'));
      dispatch('reset');
    } catch (err) {
      console.error('Failed to reset transcription settings:', err);
      toastStore.error($t('settings.speakerIdentification.resetFailed'));
    } finally {
      resetting = false;
    }
  }
</script>

<div class="speaker-detection-settings tx-form">
  {#if loading}
    <SettingsSkeleton variant="form" count={3} label={$t('settings.transcription.loading')} />
  {:else}
    <div class="settings-form">
      <SpeakerDetectionProviderCard
        bind:diarizationSource
        bind:diarizationAsrConfigUuid
        {pipeline}
        {choices}
        {saved}
        locked={sourceLocked}
        disabled={saving || resetting}
        keyEnabled={pyannoteKeyEnabled}
        on:navigate={(e) => dispatch('navigate', e.detail)}
        on:deleted={(e) => e.detail.sourceReverted && reloadSource()}
      />

      {#if diarizationSource === 'off'}
        <p class="field-desc dimmed">{$t('settings.speakerIdentification.source.offNote')}</p>
      {/if}

      <FormActions
        {saving}
        {resetting}
        dirty={settingsChanged}
        on:save={saveSettings}
        on:reset={resetToDefaults}
      />
    </div>
  {/if}
</div>
