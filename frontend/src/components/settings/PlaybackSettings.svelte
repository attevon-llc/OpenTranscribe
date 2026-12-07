<script lang="ts">
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import FormField from '$components/ui/FormField.svelte';
  import { onMount } from 'svelte';
  import { AdminSettingsApi, type PlaybackConfig } from '$lib/api/adminSettings';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import { getErrorMessage } from '$lib/utils/apiError';

  const HEIGHTS: PlaybackConfig['max_height'][] = [480, 720, 1080];

  let loading = true;
  let saving = false;
  let transcode: PlaybackConfig['video_transcode'] = 'auto';
  let height: PlaybackConfig['max_height'] = 720;
  let encoder: PlaybackConfig['video_encoder'] = 'auto';
  let saved: PlaybackConfig = { video_transcode: 'auto', max_height: 720, video_encoder: 'auto' };

  $: hasChanges =
    transcode !== saved.video_transcode ||
    height !== saved.max_height ||
    encoder !== saved.video_encoder;

  function apply(config: PlaybackConfig) {
    saved = config;
    transcode = config.video_transcode;
    height = config.max_height;
    encoder = config.video_encoder;
  }

  onMount(async () => {
    try {
      apply(await AdminSettingsApi.getPlaybackConfig());
    } catch (err: unknown) {
      console.error('Error loading playback settings:', err);
      toastStore.error($t('settings.playback.loadFailed'));
    } finally {
      loading = false;
    }
  });

  async function save() {
    saving = true;
    try {
      apply(
        await AdminSettingsApi.updatePlaybackConfig({
          ...(transcode !== saved.video_transcode && { video_transcode: transcode }),
          ...(height !== saved.max_height && { max_height: height }),
          ...(encoder !== saved.video_encoder && { video_encoder: encoder }),
        })
      );
      toastStore.success($t('settings.playback.saved'));
    } catch (err: unknown) {
      console.error('Error saving playback settings:', err);
      toastStore.error(getErrorMessage(err, $t('settings.playback.saveFailed')));
    } finally {
      saving = false;
    }
  }
</script>

<SettingsCard title={$t('settings.playback.title')} description={$t('settings.playback.description')}>
  {#if loading}
    <SettingsSkeleton variant="form" count={3} label={$t('common.loading')} />
  {:else}
    <div class="settings-form">
      <FormField
        id="playback-transcode"
        label={$t('settings.playback.transcodeLabel')}
        labelSize="md"
        hint={$t('settings.playback.transcodeHint')}
        let:describedby
      >
        <select
          id="playback-transcode"
          aria-describedby={describedby}
          bind:value={transcode}
          class="form-select"
        >
          <option value="auto">{$t('settings.playback.transcodeAuto')}</option>
          <option value="off">{$t('settings.playback.transcodeOff')}</option>
        </select>
      </FormField>

      <FormField
        id="playback-max-height"
        label={$t('settings.playback.maxHeightLabel')}
        labelSize="md"
        hint={$t('settings.playback.maxHeightHint')}
        let:describedby
      >
        <select
          id="playback-max-height"
          aria-describedby={describedby}
          bind:value={height}
          disabled={transcode === 'off'}
          class="form-select"
        >
          {#each HEIGHTS as option (option)}
            <option value={option}>{option}p</option>
          {/each}
        </select>
      </FormField>

      <FormField
        id="playback-encoder"
        label={$t('settings.playback.encoderLabel')}
        labelSize="md"
        hint={$t('settings.playback.encoderHint')}
        let:describedby
      >
        <select
          id="playback-encoder"
          aria-describedby={describedby}
          bind:value={encoder}
          disabled={transcode === 'off'}
          class="form-select"
        >
          <option value="auto">{$t('settings.playback.encoderAuto')}</option>
          <option value="cpu">{$t('settings.playback.encoderCpu')}</option>
        </select>
      </FormField>

      <div class="button-row">
        <button
          type="button"
          class="btn btn-primary"
          on:click={save}
          disabled={saving || !hasChanges}
        >
          {saving ? $t('common.saving') : $t('common.save')}
        </button>
      </div>
    </div>
  {/if}
</SettingsCard>

<style>
  .settings-form {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .form-select {
    width: 100%;
    cursor: pointer;
  }

  .form-select:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .button-row {
    display: flex;
    justify-content: flex-end;
  }

  @media (max-width: 768px) {
    .button-row .btn {
      width: 100%;
      min-height: 44px;
    }
  }
</style>
