<!--
  AsrPolicyPanel.svelte - the Transcription > Provider policy tab (super administrators; the tab is
  locked for an admin, so this never mounts for one and no request is made). The policy itself is
  `CloudProviderPolicy`; "Add shared credentials" opens the one config editor (`ASRConfigModal`,
  preset to that provider, shared) instead of a second key form, and a save re-reads both the policy
  and the shared ASR settings store so the other tabs follow.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import ASRConfigModal from '$components/settings/ASRConfigModal.svelte';
  import CloudProviderPolicy from './CloudProviderPolicy.svelte';
  import type { ASRProvider } from '$lib/api/asrSettings';
  import type { AsrSettingsStore } from '$lib/settings/asrSettingsState';
  import { lockScroll, unlockScroll } from '$lib/ui/scrollLock';

  export let asr: AsrSettingsStore;

  let policy: CloudProviderPolicy | undefined;
  let showEditor = false;
  let presetProvider: ASRProvider | '' = '';

  onMount(() => {
    // The editor needs the provider catalog; a failure here only leaves its lists empty.
    asr.ensureLoaded().catch(() => undefined);
  });

  function openShared(providerId: string) {
    presetProvider = providerId as ASRProvider;
    showEditor = true;
  }

  let scrollLocked = false;
  function syncScrollLock(open: boolean) {
    if (open === scrollLocked) return;
    if (open) lockScroll();
    else unlockScroll();
    scrollLocked = open;
  }
  $: syncScrollLock(showEditor);
</script>

<CloudProviderPolicy bind:this={policy} on:addshared={(e) => openShared(e.detail.providerId)} />

<ASRConfigModal
  bind:show={showEditor}
  editingConfig={null}
  providers={$asr.providers}
  diarizationSource={$asr.diarizationSource}
  deploymentMode={$asr.isLite ? 'lite' : 'full'}
  firstConfig={$asr.configurations.length === 0 && $asr.sharedConfigurations.length === 0}
  {presetProvider}
  presetShared
  on:saved={() => {
    void asr.reload();
    void policy?.reload();
  }}
  on:close={() => {
    showEditor = false;
    presetProvider = '';
  }}
/>
