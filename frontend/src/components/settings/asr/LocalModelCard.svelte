<!--
  LocalModelCard.svelte - this server's active transcription model, read-only for everyone: name,
  one description line and its flags (speakers/timing from the catalog's `local` entry, then
  translation and language support from `model_info`). Admins also see the replaced-model notice.
  Installing or switching models is the Model library tab.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import CapabilityBadges from '$components/settings/CapabilityBadges.svelte';
  import LocalModelReplacedNotice from '$components/settings/localModels/LocalModelReplacedNotice.svelte';
  import type { ModelCapability } from '$lib/settings/asrCapabilities';
  import type { AsrSettingsState } from '$lib/settings/asrSettingsState';
  import { localWhisperDescription } from '$lib/i18n/backendLabels';
  import { t } from '$stores/app/locale';

  export let state: AsrSettingsState;
  export let capability: Pick<ModelCapability, 'returnsSpeakers' | 'timing'> | null = null;
  export let isAdmin = false;
  export let isSuperAdmin = false;

  const dispatch = createEventDispatcher<{ dismissed: void }>();

  $: info = state.localModelInfo;
  $: name = info?.display_name || state.activeLocalModel;
</script>

<div class="local-model-section">
  <SettingsCard title={$t('settings.asrProvider.localGpuModel')}>
    <div class="model-row">
      <div class="model-name-display">
        <span class="model-label">{name}</span>
        {#if info?.description || info?.vram_hint_gb}
          <span class="model-desc">{localWhisperDescription($t, info)}</span>
        {/if}
      </div>
      {#if info}
        <div class="model-capabilities">
          {#if capability}
            <CapabilityBadges
              returnsSpeakers={capability.returnsSpeakers}
              timing={capability.timing}
            />
          {/if}
          <span
            class="cap-badge"
            class:cap-yes={info.supports_translation}
            class:cap-no={!info.supports_translation}
          >
            <span
              class="cap-mark"
              role="img"
              aria-label={$t(info.supports_translation ? 'common.yes' : 'common.no')}
            >
              <MenuIcon name={info.supports_translation ? 'check' : 'x'} size="xs" />
            </span>
            {$t('settings.asrProvider.capTranslation')}
          </span>
          <span class="cap-badge cap-neutral">
            {info.language_support === 'english_optimized'
              ? $t('settings.asrProvider.capEnglishOptimized')
              : $t('settings.asrProvider.capMultilingual')}
          </span>
        </div>
      {/if}
    </div>
    {#if isAdmin && state.localModelReplacement}
      <LocalModelReplacedNotice
        replacement={state.localModelReplacement}
        activeModel={name}
        canDismiss={isSuperAdmin}
        on:dismissed={() => dispatch('dismissed')}
      />
    {/if}
  </SettingsCard>
</div>

<style>
  .model-row {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    justify-content: space-between;
    gap: var(--space-2) var(--space-4);
  }

  .model-name-display {
    display: grid;
    gap: var(--space-0-5);
  }

  .model-label {
    font-size: var(--settings-item-title-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .model-desc {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .model-capabilities {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1-5);
  }

  .cap-badge {
    display: inline-flex;
    align-items: center;
    padding: var(--space-0-5) var(--space-2);
    border-radius: var(--radius-sm);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-medium);
    white-space: nowrap;
  }

  .cap-mark {
    display: inline-flex;
    margin-inline-end: var(--space-1);
  }

  .cap-yes {
    background: var(--success-bg);
    color: var(--success-text);
  }

  .cap-no {
    background: rgba(var(--error-color-rgb), 0.08);
    color: var(--error-text);
  }

  .cap-neutral {
    background: rgba(var(--primary-color-rgb), 0.08);
    color: var(--primary-on-surface);
  }
</style>
