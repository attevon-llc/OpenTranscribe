<!--
  TranscriptionSection.svelte - the "Transcription" Settings entry: turning speech into words.

  Tabs (from `transcriptionTabs`, by capability and role): Language, Model, Model library,
  Cloud providers, Provider policy, Vocabulary, Accuracy & Cleanup. Who spoke when is a different
  job and lives in SpeakerIdentificationSection. Model, Cloud providers and Provider policy show
  one ASR state, so this shell creates ONE `asrSettingsState` store and hands it to each panel;
  the panels load it on first mount.

  Panels stay mounted once visited and are only hidden when inactive: the language and accuracy
  forms hold unsaved edits and report them upward, so unmounting on a tab switch would silently
  discard them. This shell owns the section's dirty flag; the forms only dispatch `change`.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { settingsModalStore } from '$stores/settings/settingsModalStore';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import TranscriptionLanguageSettings from '$components/settings/TranscriptionLanguageSettings.svelte';
  import TranscriptionAccuracySettings from '$components/settings/TranscriptionAccuracySettings.svelte';
  import CustomVocabularySettings from '$components/settings/CustomVocabularySettings.svelte';
  import AsrModelPanel from '$components/settings/asr/AsrModelPanel.svelte';
  import AsrCloudProviders from '$components/settings/asr/AsrCloudProviders.svelte';
  import AsrPolicyPanel from '$components/settings/asr/AsrPolicyPanel.svelte';
  import LocalModelLibrary from '$components/settings/localModels/LocalModelLibrary.svelte';
  import { createAsrSettingsState } from '$lib/settings/asrSettingsState';
  import {
    transcriptionTabs,
    resolveTranscriptionTab,
    type TranscriptionTabId,
  } from '$lib/settings/transcriptionTabs';

  /** Deep-link support: alias ids (`asr-provider`, `local-models`, ...) open their tab. */
  export let initialTab: TranscriptionTabId = 'tx-language';
  export let isAdmin = false;
  export let isSuperAdmin = false;
  export let prefsCap = true;
  export let asrCap = true;
  export let modelSelectionCap = true;
  export let vocabCap = true;

  const asr = createAsrSettingsState({ userProviders: asrCap, modelSelection: modelSelectionCap });

  // Whether this deployment is lite is only known once the ASR status is read, and the library
  // tab must never show on lite, so an admin's section loads it itself and holds the tab back
  // until it is known.
  $: needsLiteFlag = isAdmin && modelSelectionCap;
  onMount(() => {
    if (needsLiteFlag) asr.ensureLoaded().catch(() => undefined);
  });
  $: liteUnknown = needsLiteFlag && !$asr.loaded;

  $: specs = transcriptionTabs({
    isAdmin,
    isSuperAdmin,
    prefsCap,
    asrCap,
    modelSelectionCap,
    vocabCap,
    lite: $asr.isLite || liteUnknown,
  });

  // string, not the id union: <Tabs bind:activeId> is string-typed.
  let activeId: string = initialTab;
  let seenInitial = initialTab;
  function followInitialTab(requested: typeof initialTab) {
    if (requested === seenInitial) return;
    seenInitial = requested;
    activeId = requested;
  }
  $: followInitialTab(initialTab);
  // A tab the deployment lacks (or that vanished on a capability change) is never left active.
  // While the lite flag is pending a deep link to the library keeps its request, so it opens
  // once the tab is known (unless the load fails).
  $: if (!liteUnknown || $asr.loadFailed) {
    const next = resolveTranscriptionTab(activeId as TranscriptionTabId, specs);
    if (next && next !== activeId) activeId = next;
  }

  const visited: Record<string, boolean> = {};
  $: if (activeId) visited[activeId] = true;

  const dirty = { language: false, accuracy: false };
  $: settingsModalStore.setDirty('transcription', dirty.language || dirty.accuracy);

  const labelKey: Record<TranscriptionTabId, string> = {
    'tx-language': 'settings.transcription.tabs.language',
    'tx-model': 'settings.transcription.tabs.model',
    'tx-library': 'settings.transcription.tabs.library',
    'tx-cloud': 'settings.transcription.tabs.cloud',
    'tx-policy': 'settings.transcription.tabs.policy',
    'tx-vocabulary': 'settings.transcription.tabs.vocabulary',
    'tx-accuracy': 'settings.transcription.tabs.accuracy',
  };

  $: tabItems = specs.map<TabItem>((spec) => {
    const label = $t(labelKey[spec.id]);
    if (spec.locked) {
      return {
        id: spec.id,
        label,
        disabled: true,
        marker: { icon: 'lock', label: $t('settings.nav.requiresSuperAdmin') },
        title: $t('settings.nav.requiresSuperAdmin'),
      };
    }
    const hasEdits =
      (spec.id === 'tx-language' && dirty.language) ||
      (spec.id === 'tx-accuracy' && dirty.accuracy);
    return {
      id: spec.id,
      label,
      ...(hasEdits ? { marker: { icon: 'dot', label: $t('common.unsavedChanges') } } : {}),
    };
  });

  // Reactive, so a tab that appears or locks later (lite is known after the ASR load) re-renders.
  $: openIds = new Set(specs.filter((spec) => !spec.locked).map((spec) => spec.id));
  const showCloud = () => (activeId = 'tx-cloud');
</script>

<div class="transcription-section" data-testid="transcription-section">
  {#if tabItems.length > 1}
    <Tabs
      sticky
      wrap
      tabs={tabItems}
      bind:activeId
      ariaLabel={$t('settings.transcription.tabs.ariaLabel')}
    />
  {/if}

  {#if openIds.has('tx-language')}
    <div
      id="tabpanel-tx-language"
      role="tabpanel"
      aria-labelledby="tab-tx-language"
      hidden={activeId !== 'tx-language'}
    >
      {#if visited['tx-language']}
        <TranscriptionLanguageSettings on:change={(e) => (dirty.language = e.detail.hasChanges)} />
      {/if}
    </div>
  {/if}

  {#if openIds.has('tx-model')}
    <div
      id="tabpanel-tx-model"
      role="tabpanel"
      aria-labelledby="tab-tx-model"
      hidden={activeId !== 'tx-model'}
    >
      {#if visited['tx-model']}
        <AsrModelPanel
          {asr}
          {isAdmin}
          {isSuperAdmin}
          userProvidersCap={asrCap}
          on:manage={showCloud}
        />
      {/if}
    </div>
  {/if}

  {#if openIds.has('tx-library')}
    <div
      id="tabpanel-tx-library"
      role="tabpanel"
      aria-labelledby="tab-tx-library"
      hidden={activeId !== 'tx-library'}
    >
      {#if visited['tx-library']}
        <LocalModelLibrary on:activated={() => void asr.refreshLocalModel()} />
      {/if}
    </div>
  {/if}

  {#if openIds.has('tx-cloud')}
    <div
      id="tabpanel-tx-cloud"
      role="tabpanel"
      aria-labelledby="tab-tx-cloud"
      hidden={activeId !== 'tx-cloud'}
    >
      {#if visited['tx-cloud']}<AsrCloudProviders {asr} {isAdmin} />{/if}
    </div>
  {/if}

  {#if openIds.has('tx-policy')}
    <div
      id="tabpanel-tx-policy"
      role="tabpanel"
      aria-labelledby="tab-tx-policy"
      hidden={activeId !== 'tx-policy'}
    >
      {#if visited['tx-policy']}<AsrPolicyPanel {asr} />{/if}
    </div>
  {/if}

  {#if openIds.has('tx-vocabulary')}
    <div
      id="tabpanel-tx-vocabulary"
      role="tabpanel"
      aria-labelledby="tab-tx-vocabulary"
      hidden={activeId !== 'tx-vocabulary'}
    >
      {#if visited['tx-vocabulary']}<CustomVocabularySettings />{/if}
    </div>
  {/if}

  {#if openIds.has('tx-accuracy')}
    <div
      id="tabpanel-tx-accuracy"
      role="tabpanel"
      aria-labelledby="tab-tx-accuracy"
      hidden={activeId !== 'tx-accuracy'}
    >
      {#if visited['tx-accuracy']}
        <TranscriptionAccuracySettings on:change={(e) => (dirty.accuracy = e.detail.hasChanges)} />
      {/if}
    </div>
  {/if}
</div>
