<script lang="ts">
  /**
   * The AI connections panel: the list of connections, the per-task model choice and the AI
   * summary switches, with the add / edit stepper and the replace-key dialog opened from them.
   * It owns the data and every call; the pieces under `llm/` are presentational.
   */
  import { onMount } from 'svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Banner from '$components/ui/Banner.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { toastStore } from '$stores/toast';
  import { llmStatusStore } from '$stores/app/llmStatus';
  import { t, locale } from '$stores/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    LLMSettingsApi,
    type ProviderDefaults,
    type UserLLMSettings,
  } from '$lib/api/llmSettings';
  import {
    isNoConfigurationsAnswer,
    loadFailureMessage,
    resolveActiveConfiguration,
  } from '$lib/settings/llmSettingsView';
  import { deleteMessage } from '$lib/settings/llmConnectionView';
  import {
    runConnectionTest,
    runContextWindowProbe,
    runReasoningProbe,
  } from '$lib/settings/llmProbes';
  import { withShareState } from '$lib/settings/shareState';
  import ConnectionStepper from './llm/ConnectionStepper.svelte';
  import LLMConnectionList from './llm/LLMConnectionList.svelte';
  import LLMSummaryToggles from './llm/LLMSummaryToggles.svelte';
  import LLMTaskAssignments from './llm/LLMTaskAssignments.svelte';
  import ReplaceKeyDialog from './llm/ReplaceKeyDialog.svelte';
  import RegistryEnvNote from './RegistryEnvNote.svelte';

  export let onSettingsChange: (() => void) | null = null;
  export let isAdmin: boolean = false;

  let loading = false;
  /** The list could not be read: shown inline with a retry, not as a toast that is gone. */
  let loadError = '';
  let saving = false;
  /** uuid of the connection whose test is running, else null. */
  let testingUuid: string | null = null;
  /** uuid of the connection whose reasoning probe is in flight, else null. */
  let probingReasoning: string | null = null;
  let probingWindow: string | null = null;

  let supportedProviders: ProviderDefaults[] = [];
  let hasSettings = false;
  let savedConfigurations: UserLLMSettings[] = [];
  let sharedConfigurations: UserLLMSettings[] = [];
  let activeConfigurationId: string | null = null;

  let showStepper = false;
  let editingConfiguration: UserLLMSettings | null = null;
  let replacingKeyFor: UserLLMSettings | null = null;
  let tasks: LLMTaskAssignments | undefined;

  const confirmDialog = createConfirmDialog();
  const {
    isOpen: confirmOpen,
    title: confirmTitle,
    message: confirmMessage,
    confirmText: confirmLabel,
    cancelText: confirmCancelLabel,
    variant: confirmVariant,
  } = confirmDialog;

  $: usable = [...savedConfigurations, ...sharedConfigurations];
  $: defaultName = usable.find((c) => c.uuid === activeConfigurationId)?.name ?? null;

  onMount(() => {
    void loadData();
  });

  /**
   * Read the configuration list. `silent` re-reads it behind what is shown (after a save or
   * delete, whose server side effects the local list cannot know: the first configuration is
   * auto-activated, deleting the active one promotes another).
   */
  async function loadData({ silent = false }: { silent?: boolean } = {}) {
    if (!silent) loading = true;
    loadError = '';

    try {
      const [providersResponse, configurationsResponse] = await Promise.all([
        LLMSettingsApi.getSupportedProviders(),
        LLMSettingsApi.getUserConfigurations().catch((err: unknown) => {
          if (isNoConfigurationsAnswer(err)) {
            return null; // No configs — not an error
          }
          throw err;
        }),
      ]);

      supportedProviders = providersResponse.providers;

      if (configurationsResponse) {
        savedConfigurations = configurationsResponse.configurations;
        sharedConfigurations = configurationsResponse.shared_configurations || [];
        activeConfigurationId = configurationsResponse.active_configuration_id || null;
        hasSettings =
          Boolean(activeConfigurationId) &&
          resolveActiveConfiguration(
            savedConfigurations,
            sharedConfigurations,
            activeConfigurationId
          ) !== null;
      } else {
        savedConfigurations = [];
        sharedConfigurations = [];
        activeConfigurationId = null;
        hasSettings = false;
      }

      // Ask the server rather than inferring availability from this list: with no
      // configuration of the user's own, the system provider may still answer.
      void llmStatusStore.invalidate();
    } catch (err: unknown) {
      console.error('Error loading LLM providers:', err);
      // An error that is only "no LLM configured" stays quiet: the empty state covers it.
      loadError = loadFailureMessage(err, $t('settings.llmProvider.loadProvidersError')) ?? '';
    } finally {
      loading = false;
    }
  }

  function changed() {
    onSettingsChange?.();
  }

  /** Re-read the list and the task panel after anything that changes what they show. */
  async function refreshAll() {
    await Promise.all([loadData({ silent: true }), tasks?.load()]);
  }

  function openCreate() {
    editingConfiguration = null;
    showStepper = true;
  }

  function openEdit(config: UserLLMSettings) {
    editingConfiguration = config;
    showStepper = true;
  }

  function closeStepper() {
    showStepper = false;
    editingConfiguration = null;
  }

  async function handleSaved() {
    await refreshAll();
    changed();
  }

  async function handleChooseTasks() {
    await refreshAll();
    // The stepper has closed; the task panel is where the user asked to go.
    queueMicrotask(() => tasks?.reveal());
  }

  async function setDefault(config: UserLLMSettings) {
    if (config.uuid === activeConfigurationId) {
      toastStore.success($t('settings.llmProvider.configAlreadyActive'), 3000);
      return;
    }

    saving = true;
    try {
      await LLMSettingsApi.setActiveConfiguration(config.uuid);
      activeConfigurationId = config.uuid;
      hasSettings = true;

      // Re-check the new default: the server records the result on the connection.
      try {
        await LLMSettingsApi.testCurrentSettings();
      } catch {
        // The card's health line shows the outcome; activation itself succeeded.
      } finally {
        void llmStatusStore.invalidate();
      }

      toastStore.success($t('settings.llmProvider.configActivated'), 5000);
      void refreshAll();
      changed();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.llmProvider.activateFailed')), 5000);
    } finally {
      saving = false;
    }
  }

  /** Disable or enable a connection: a disabled one is skipped by every task. */
  async function toggleEnabled(config: UserLLMSettings) {
    const enable = config.is_enabled === false;
    saving = true;
    try {
      await LLMSettingsApi.updateSettings(config.uuid, { is_enabled: enable });
      toastStore.success(
        enable ? $t('llm.connections.card.enabledToast') : $t('llm.connections.card.disabledToast'),
        3000
      );
      await refreshAll();
      changed();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('llm.connections.card.toggleFailed')), 5000);
    } finally {
      saving = false;
    }
  }

  async function testSaved(config: UserLLMSettings): Promise<void> {
    testingUuid = config.uuid;
    try {
      await runConnectionTest(config, $t);
    } finally {
      testingUuid = null;
      void llmStatusStore.invalidate();
      void loadData({ silent: true });
    }
  }

  // Both probes are explicitly user-invoked, never automatic (they cost real generations or
  // calls against the configured endpoint); `$lib/settings/llmProbes` says why.
  async function probeReasoning(config: UserLLMSettings): Promise<void> {
    probingReasoning = config.uuid;
    try {
      await runReasoningProbe(config, $t);
    } finally {
      probingReasoning = null;
    }
  }

  async function probeContextWindow(config: UserLLMSettings): Promise<void> {
    probingWindow = config.uuid;
    try {
      await runContextWindowProbe(config, $t);
    } finally {
      probingWindow = null;
    }
  }

  function confirmDelete(config: UserLLMSettings) {
    confirmDialog.request(
      $t('settings.llmProvider.deleteConfigConfirmTitle'),
      deleteMessage(
        config,
        { isDefault: config.uuid === activeConfigurationId, defaultName, locale: $locale },
        $t
      ),
      () => deleteConfiguration(config),
      { confirmText: $t('common.delete'), variant: 'danger' }
    );
  }

  async function deleteConfiguration(config: UserLLMSettings) {
    saving = true;

    try {
      await LLMSettingsApi.deleteConfiguration(config.uuid);

      savedConfigurations = savedConfigurations.filter((c) => c.uuid !== config.uuid);

      // If this was the default, clear it until the re-read below says which configuration (if
      // any) the server promoted in its place.
      if (config.uuid === activeConfigurationId) {
        activeConfigurationId = null;
        hasSettings = false;
      }
      void refreshAll();

      toastStore.success($t('settings.llmProvider.configDeleted', { name: config.name }), 5000);
      changed();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.llmProvider.deleteFailed')), 5000);
    } finally {
      saving = false;
    }
  }

  function confirmDeleteAll() {
    confirmDialog.request(
      $t('settings.llmProvider.deleteAllConfirmTitle'),
      $t('settings.llmProvider.deleteAllConfirmMessage'),
      deleteAllSettings,
      { confirmText: $t('settings.llmProvider.deleteAll'), variant: 'danger' }
    );
  }

  async function deleteAllSettings() {
    if (!hasSettings) {
      toastStore.error($t('settings.llmProvider.noSettingsToDelete'));
      return;
    }

    saving = true;

    try {
      await LLMSettingsApi.deleteSettings();

      savedConfigurations = [];
      activeConfigurationId = null;
      hasSettings = false;

      void llmStatusStore.invalidate();
      void tasks?.load();

      toastStore.success($t('settings.llmProvider.allDeleted'), 5000);
      changed();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.llmProvider.deleteAllFailed')), 5000);
    } finally {
      saving = false;
    }
  }

  async function toggleShare(config: UserLLMSettings) {
    const newShared = !config.is_shared;
    const prevSharedAt = config.shared_at;

    // Optimistic update — flip the toggle immediately for a responsive UI
    savedConfigurations = withShareState(
      savedConfigurations,
      config.uuid,
      newShared,
      newShared ? new Date().toISOString() : undefined
    );

    saving = true;
    try {
      await LLMSettingsApi.toggleShare(config.uuid, newShared);
      toastStore.success(
        newShared
          ? $t('settings.llmProvider.shareEnabled')
          : $t('settings.llmProvider.shareDisabled'),
        3000
      );
    } catch (err: unknown) {
      savedConfigurations = withShareState(
        savedConfigurations,
        config.uuid,
        !newShared,
        prevSharedAt
      );
      toastStore.error(getErrorMessage(err, $t('settings.llmProvider.shareFailed')), 5000);
    } finally {
      saving = false;
    }
  }
</script>

<div class="llm-settings provider-panel">
  <RegistryEnvNote page="llm" />
  {#if loading}
    <SettingsSkeleton variant="dashboard" label={$t('common.loading')} />
  {:else if loadError}
    <Banner tone="error" spaced={false} testid="llm-load-error">
      {loadError}
      <button type="button" class="btn btn-secondary btn-sm" on:click={() => loadData()}>
        {$t('llm.connections.retry')}
      </button>
    </Banner>
  {:else}
    <LLMConnectionList
      connections={savedConfigurations}
      shared={sharedConfigurations}
      defaultId={activeConfigurationId}
      busy={saving}
      {testingUuid}
      {probingReasoning}
      {probingWindow}
      on:add={openCreate}
      on:edit={(e) => openEdit(e.detail)}
      on:setdefault={(e) => setDefault(e.detail)}
      on:test={(e) => testSaved(e.detail)}
      on:replacekey={(e) => (replacingKeyFor = e.detail)}
      on:share={(e) => toggleShare(e.detail)}
      on:reasoning={(e) => probeReasoning(e.detail)}
      on:contextwindow={(e) => probeContextWindow(e.detail)}
      on:toggleenabled={(e) => toggleEnabled(e.detail)}
      on:delete={(e) => confirmDelete(e.detail)}
      on:deleteall={confirmDeleteAll}
    />

    {#if hasSettings || sharedConfigurations.length > 0}
      <LLMTaskAssignments
        bind:this={tasks}
        connections={usable}
        defaultId={activeConfigurationId}
        on:changed={() => void loadData({ silent: true })}
      />
      <LLMSummaryToggles {isAdmin} />
    {/if}
  {/if}
</div>

<ConnectionStepper
  bind:show={showStepper}
  editingConfig={editingConfiguration}
  {supportedProviders}
  on:saved={handleSaved}
  on:defaultchanged={() => void refreshAll().then(changed)}
  on:choosetasks={handleChooseTasks}
  on:close={closeStepper}
/>

<ReplaceKeyDialog
  config={replacingKeyFor}
  on:replaced={() => void refreshAll()}
  on:close={() => (replacingKeyFor = null)}
/>

<ConfirmationModal
  bind:isOpen={$confirmOpen}
  title={$confirmTitle}
  message={$confirmMessage}
  confirmText={$confirmLabel}
  cancelText={$confirmCancelLabel}
  variant={$confirmVariant}
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>

<style>
  .llm-settings {
    max-width: 800px;
    margin: 0 auto;
  }

  @media (max-width: 768px) {
    .llm-settings {
      max-width: 100%;
    }
  }
</style>
