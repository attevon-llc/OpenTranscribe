<!--
  AsrModelPanel.svelte - the Transcription > Model tab: what transcribes this user's uploads.

  Three cards, decision first (progressive disclosure, one job each): "Transcribe with" (the
  select over this server's model and saved providers, only with `asr.user_providers`), the
  engine family (AsrEngineSettings), and this server's model (read-only; the library tab is
  where admins change it). Lite has no local model and says so instead.
-->
<script lang="ts">
  import { createEventDispatcher, onMount } from 'svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import AsrEngineSettings from '$components/settings/AsrEngineSettings.svelte';
  import AsrInUseCard from './AsrInUseCard.svelte';
  import LocalModelCard from './LocalModelCard.svelte';
  import { modelCapability } from '$lib/settings/asrCapabilities';
  import { PIPELINE_ISSUE_KEYS } from '$lib/settings/pipelineKeys';
  import type { AsrSettingsStore } from '$lib/settings/asrSettingsState';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { toastStore } from '$stores/app/toast';
  import { t } from '$stores/app/locale';

  export let asr: AsrSettingsStore;
  export let isAdmin = false;
  export let isSuperAdmin = false;
  export let userProvidersCap = true;

  const dispatch = createEventDispatcher<{ manage: void }>();

  onMount(() => {
    asr.ensureLoaded().catch((err: unknown) => {
      toastStore.error(getErrorMessage(err, $t('settings.asrProvider.loadError')), 5000);
    });
  });

  $: state = $asr;
  $: localCapability = state.activeLocalModel
    ? modelCapability(state.providers, 'local', state.activeLocalModel)
    : null;
</script>

<div class="asr-model-panel">
  {#if !state.loaded && !state.loadFailed}
    <SettingsSkeleton variant="form" label={$t('settings.asrProvider.loading')} />
  {:else}
    {#if userProvidersCap}
      <AsrInUseCard {asr} {isAdmin} on:manage={() => dispatch('manage')} />
    {/if}
    <AsrEngineSettings />
    {#if state.isLite}
      <p class="settings-panel-note lite-note" data-testid="asr-lite-note">
        {$t(PIPELINE_ISSUE_KEYS.local_asr_unavailable)}
      </p>
    {:else if state.activeLocalModel}
      <LocalModelCard
        {state}
        capability={localCapability}
        {isAdmin}
        {isSuperAdmin}
        on:dismissed={() => asr.update((s) => ({ ...s, localModelReplacement: null }))}
      />
    {/if}
  {/if}
</div>

<style>
  .asr-model-panel {
    display: grid;
    gap: var(--settings-card-gap);
  }

  .lite-note {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
</style>
