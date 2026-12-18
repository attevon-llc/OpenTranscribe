<!--
  Test host: the ASR panels of the Transcription tabs on one page over ONE shared store, mounted
  by the same rule the section uses (`transcriptionTabs`: present and unlocked), so a test can
  assert across tabs (a change on Cloud providers shows on Model) without clicking tab strips.
-->
<script lang="ts">
  import AsrModelPanel from './AsrModelPanel.svelte';
  import AsrCloudProviders from './AsrCloudProviders.svelte';
  import AsrPolicyPanel from './AsrPolicyPanel.svelte';
  import LocalModelLibrary from '$components/settings/localModels/LocalModelLibrary.svelte';
  import { createAsrSettingsState } from '$lib/settings/asrSettingsState';
  import { transcriptionTabs, type TranscriptionTabId } from '$lib/settings/transcriptionTabs';

  export let isAdmin = false;
  export let isSuperAdmin = false;
  export let userProvidersCap = true;
  export let modelSelectionCap = true;

  const asr = createAsrSettingsState({
    userProviders: userProvidersCap,
    modelSelection: modelSelectionCap,
  });

  $: tabs = transcriptionTabs({
    isAdmin,
    isSuperAdmin,
    prefsCap: true,
    asrCap: userProvidersCap,
    modelSelectionCap,
    vocabCap: true,
    lite: $asr.isLite,
  });
  $: openIds = new Set(tabs.filter((tab) => !tab.locked).map((tab) => tab.id));
  const open = (ids: Set<TranscriptionTabId>, id: TranscriptionTabId) => ids.has(id);
</script>

{#if open(openIds, 'tx-model')}
  <AsrModelPanel {asr} {isAdmin} {isSuperAdmin} {userProvidersCap} />
{/if}
{#if open(openIds, 'tx-library')}
  <LocalModelLibrary on:activated={() => void asr.refreshLocalModel()} />
{/if}
{#if open(openIds, 'tx-cloud')}
  <AsrCloudProviders {asr} {isAdmin} />
{/if}
{#if open(openIds, 'tx-policy')}
  <AsrPolicyPanel {asr} />
{/if}
