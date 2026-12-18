<!--
  AsrCloudProviders.svelte - the Transcription > Cloud providers tab: this user's saved cloud
  provider configurations, the ones shared with them, and the add / edit / delete flow.

  Owns every provider call on this tab and writes the result into the shared ASR settings store,
  so the Model tab's "Transcribe with" select follows. Rows are `AsrConfigRow` (one primary action
  plus an overflow menu); the editor is `ASRConfigModal`.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import ASRConfigModal from '$components/settings/ASRConfigModal.svelte';
  import AsrConfigRow from './AsrConfigRow.svelte';
  import RegistryEnvNote from '$components/settings/RegistryEnvNote.svelte';
  import { ASRSettingsApi, type UserASRSettingsResponse } from '$lib/api/asrSettings';
  import { modelCapability } from '$lib/settings/asrCapabilities';
  import { changeMessages } from '$lib/settings/asrOutcome';
  import { announceChanges, failureText } from '$lib/settings/asrChangeToasts';
  import type { AsrSettingsStore } from '$lib/settings/asrSettingsState';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { lockScroll, unlockScroll } from '$lib/ui/scrollLock';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';

  export let asr: AsrSettingsStore;
  export let isAdmin = false;

  let saving = false;
  // Tests run independently per row: a Set, so one finishing never clears another's spinner.
  let testingIds = new Set<string>();
  const setTesting = (uuid: string, on: boolean) => {
    const next = new Set(testingIds);
    if (on) next.add(uuid);
    else next.delete(uuid);
    testingIds = next;
  };
  let showEditor = false;
  let editing: UserASRSettingsResponse | null = null;

  const confirmDialog = createConfirmDialog();
  const { isOpen, title, message, confirmText, variant } = confirmDialog;

  onMount(() => {
    asr.ensureLoaded().catch((err: unknown) => {
      toastStore.error(getErrorMessage(err, $t('settings.asrProvider.loadError')), 5000);
    });
  });

  $: state = $asr;
  $: enabledIds = new Set(state.providers.map((p) => p.id));
  function notEnabled(id: string): boolean {
    return !isAdmin && state.providers.length > 0 && !enabledIds.has(id);
  }
  $: noCloudEnabled =
    !isAdmin && state.providers.length > 0 && state.providers.every((p) => p.provider === 'local');
  $: hasAny = state.configurations.length > 0 || state.sharedConfigurations.length > 0;

  const experimental = (id: string) =>
    state.providers.find((p) => p.id === id)?.status === 'experimental';

  function capabilitiesFor(config: UserASRSettingsResponse) {
    const capability = modelCapability(state.providers, config.provider, config.model_name);
    return {
      returnsSpeakers: capability?.returnsSpeakers ?? null,
      timing: capability?.timing ?? null,
      adapterBilling:
        state.diarizationSource === 'asr_config' && state.diarizerConfigUuid === config.uuid,
    };
  }

  /** A deleted config that was the speaker detector sends the source back to Automatic. */
  function afterDelete(reverted: boolean) {
    if (reverted)
      asr.update((s) => ({ ...s, diarizationSource: 'provider', diarizerConfigUuid: null }));
  }

  async function run(work: () => Promise<void>) {
    saving = true;
    try {
      await work();
    } finally {
      saving = false;
    }
  }

  const activate = (config: UserASRSettingsResponse) =>
    run(async () => {
      try {
        const result = await ASRSettingsApi.setActive(config.uuid);
        asr.update((s) => ({ ...s, activeConfigurationId: config.uuid, usingLocalDefault: false }));
        toastStore.success(`${$t('settings.asrProvider.setActive')} — ${config.name}`);
        announceChanges(changeMessages(result), $t);
      } catch (err: unknown) {
        toastStore.error(failureText(err, 'settings.asrProvider.activateFailed', $t), 5000);
      }
    });

  async function test(config: UserASRSettingsResponse) {
    setTesting(config.uuid, true);
    try {
      const result = await ASRSettingsApi.testSavedConfig(config.uuid);
      await asr.reload();
      if (result.success) toastStore.success(`${config.name}: ${result.message}`, 5000);
      else toastStore.error(`${config.name}: ${result.message}`, 8000);
    } catch (err: unknown) {
      toastStore.error(
        `${config.name}: ${getErrorMessage(err, $t('settings.asrProvider.testFailed'))}`,
        8000
      );
    } finally {
      setTesting(config.uuid, false);
    }
  }

  const toggleShare = (config: UserASRSettingsResponse) =>
    run(async () => {
      const next = !config.is_shared;
      try {
        await ASRSettingsApi.toggleShare(config.uuid, next);
        asr.update((s) => ({
          ...s,
          configurations: s.configurations.map((c) =>
            c.uuid === config.uuid
              ? { ...c, is_shared: next, shared_at: next ? new Date().toISOString() : undefined }
              : c
          ),
        }));
        toastStore.success(
          $t(next ? 'settings.asrProvider.shareEnabled' : 'settings.asrProvider.shareDisabled'),
          3000
        );
      } catch (err: unknown) {
        toastStore.error(getErrorMessage(err, $t('settings.asrProvider.shareFailed')), 5000);
      }
    });

  const toggleEnabled = (config: UserASRSettingsResponse) =>
    run(async () => {
      const enable = config.is_active === false;
      try {
        await ASRSettingsApi.setEnabled(config.uuid, enable);
        asr.update((s) => {
          const offActive = !enable && config.uuid === s.activeConfigurationId;
          return {
            ...s,
            configurations: s.configurations.map((c) =>
              c.uuid === config.uuid ? { ...c, is_active: enable } : c
            ),
            // An off configuration is treated as absent: the account is on the default now.
            ...(offActive ? { activeConfigurationId: null, usingLocalDefault: true } : {}),
          };
        });
        toastStore.success(
          $t(enable ? 'settings.asrProvider.enableOn' : 'settings.asrProvider.enableOff'),
          3000
        );
      } catch (err: unknown) {
        toastStore.error(failureText(err, 'settings.asrProvider.enableFailed', $t), 5000);
      }
    });

  function confirmDelete(config: UserASRSettingsResponse) {
    confirmDialog.request(
      $t('settings.asrProvider.deleteConfirmTitle'),
      $t('settings.asrProvider.deleteConfirmMessage', { name: config.name }),
      () =>
        run(async () => {
          try {
            const result = await ASRSettingsApi.deleteConfig(config.uuid);
            await asr.reload();
            toastStore.success($t('settings.asrProvider.deleted', { name: config.name }));
            afterDelete(result.diarizer_source_reverted);
            announceChanges(changeMessages(result), $t);
          } catch (err: unknown) {
            toastStore.error(failureText(err, 'settings.asrProvider.deleteFailed', $t), 5000);
          }
        }),
      { confirmText: $t('common.delete'), variant: 'danger' }
    );
  }

  function confirmDeleteAll() {
    confirmDialog.request(
      $t('settings.asrProvider.deleteAllConfirmTitle'),
      $t('settings.asrProvider.deleteAllConfirmMessage'),
      () =>
        run(async () => {
          try {
            const result = await ASRSettingsApi.deleteAll();
            asr.update((s) => ({
              ...s,
              configurations: [],
              activeConfigurationId: null,
              usingLocalDefault: true,
            }));
            toastStore.success($t('settings.asrProvider.deletedAll'));
            afterDelete(result.diarizer_source_reverted);
            announceChanges(changeMessages(result), $t);
          } catch (err: unknown) {
            toastStore.error(failureText(err, 'settings.asrProvider.deleteAllFailed', $t), 5000);
          }
        }),
      { confirmText: $t('settings.asrProvider.deleteAll'), variant: 'danger' }
    );
  }

  function onRow(config: UserASRSettingsResponse, action: string) {
    if (action === 'activate') void activate(config);
    else if (action === 'test') void test(config);
    else if (action === 'edit') openEditor(config);
    else if (action === 'share') void toggleShare(config);
    else if (action === 'delete') confirmDelete(config);
    else if (action === 'toggleEnabled') void toggleEnabled(config);
  }

  function openEditor(config: UserASRSettingsResponse | null) {
    editing = config;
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

<div class="asr-cloud" data-testid="asr-cloud-providers">
  <p class="settings-tab-intro">{$t('settings.asrProvider.description')}</p>
  <RegistryEnvNote page="asr-providers" />

  {#if !state.loaded && !state.loadFailed}
    <SettingsSkeleton variant="rows" label={$t('settings.asrProvider.loading')} />
  {:else}
    {#if noCloudEnabled}
      <p class="settings-panel-note" data-testid="asr-policy-none-enabled">
        {$t('settings.asrPolicy.noneEnabled')}
      </p>
    {/if}

    {#if hasAny}
      <div class="list-head">
        <h4 class="list-title">{$t('settings.asrProvider.inUse.yours')}</h4>
        <button
          class="btn btn-primary btn-sm add-button"
          on:click={() => openEditor(null)}
          disabled={saving}
        >
          <MenuIcon name="plus" size="sm" />
          {$t('settings.asrProvider.addConfig')}
        </button>
      </div>
      {#if state.configurations.length > 0}
        <ul class="config-list">
          {#each state.configurations as config (config.uuid)}
            <AsrConfigRow
              {config}
              active={config.uuid === state.activeConfigurationId}
              notEnabled={notEnabled(config.provider)}
              experimental={experimental(config.provider)}
              capabilities={capabilitiesFor(config)}
              {saving}
              testing={testingIds.has(config.uuid)}
              on:activate={() => onRow(config, 'activate')}
              on:test={() => onRow(config, 'test')}
              on:edit={() => onRow(config, 'edit')}
              on:share={() => onRow(config, 'share')}
              on:delete={() => onRow(config, 'delete')}
              on:toggleEnabled={() => onRow(config, 'toggleEnabled')}
            />
          {/each}
        </ul>
      {/if}

      {#if state.sharedConfigurations.length > 0}
        <h4 class="list-title shared-title">{$t('settings.asrProvider.sharedByOthers')}</h4>
        <ul class="config-list">
          {#each state.sharedConfigurations as config (config.uuid)}
            <AsrConfigRow
              {config}
              shared
              active={config.uuid === state.activeConfigurationId}
              notEnabled={notEnabled(config.provider)}
              capabilities={capabilitiesFor(config)}
              {saving}
              testing={testingIds.has(config.uuid)}
              on:activate={() => onRow(config, 'activate')}
              on:test={() => onRow(config, 'test')}
            />
          {/each}
        </ul>
      {/if}

      {#if state.configurations.length > 0}
        <div class="delete-all">
          <button
            class="btn btn-danger-outline btn-sm"
            on:click={confirmDeleteAll}
            disabled={saving}
          >
            {$t('settings.asrProvider.deleteAll')}
          </button>
        </div>
      {/if}
    {:else}
      <EmptyState
        bordered
        title={$t('settings.asrProvider.emptyTitle')}
        description={$t('settings.asrProvider.emptyDescription')}
      >
        <span slot="icon"><MenuIcon name="audio-wav" size="xl" /></span>
        <button class="btn btn-primary add-button" on:click={() => openEditor(null)}>
          <MenuIcon name="plus" size="sm" />
          {$t('settings.asrProvider.addConfig')}
        </button>
      </EmptyState>
    {/if}
  {/if}
</div>

<ASRConfigModal
  bind:show={showEditor}
  editingConfig={editing}
  providers={state.providers}
  diarizationSource={state.diarizationSource}
  deploymentMode={state.isLite ? 'lite' : 'full'}
  firstConfig={!hasAny}
  on:saved={() => void asr.reload()}
  on:close={() => {
    showEditor = false;
    editing = null;
  }}
/>

<ConfirmationModal
  bind:isOpen={$isOpen}
  title={$title}
  message={$message}
  confirmText={$confirmText}
  variant={$variant}
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>

<style>
  .asr-cloud {
    display: grid;
    gap: var(--settings-stack-gap);
  }

  .asr-cloud .settings-tab-intro {
    margin: 0;
  }

  .list-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
  }

  .list-title {
    margin: 0;
    font-size: var(--settings-card-title-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .shared-title {
    margin-top: var(--space-2);
  }

  .config-list {
    margin: 0;
    padding: 0;
    list-style: none;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-color);
    overflow: hidden;
  }

  .delete-all {
    display: flex;
    justify-content: flex-end;
  }
</style>
