<script lang="ts">
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  /**
   * Watch Sources settings panel — the coordinator.
   *
   * Owns every API call and all source-of-truth state; the children under
   * `watchSources/` are presentational and dispatch events up. See
   * `watchSources/CLAUDE.md`.
   */
  import { onMount } from 'svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import Tabs, { type TabItem } from '$components/ui/Tabs.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import WatchSourceModal from './WatchSourceModal.svelte';
  import EmailConfigModal from './EmailConfigModal.svelte';
  import WatchSourceCard from './watchSources/WatchSourceCard.svelte';
  import EmailConfigList from './watchSources/EmailConfigList.svelte';
  import GlobalWatchSettingsForm from './watchSources/GlobalWatchSettingsForm.svelte';
  import WatchSourceFilesModal from './watchSources/WatchSourceFilesModal.svelte';
  import WatchSourceEmailLinksModal from './watchSources/WatchSourceEmailLinksModal.svelte';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { user } from '$stores/auth/auth';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    watchSourcesTabs,
    resolveWatchSourcesTab,
    type WatchSourcesTabId,
  } from '$lib/settings/watchSourcesTabs';
  import {
    getCapabilities,
    getWatchSources,
    deleteWatchSource,
    updateWatchSource,
    testWatchSource,
    scanWatchSource,
    getWatchSourceStats,
    getEmailConfigs,
    deleteEmailConfig,
    testEmailConfig,
    getGlobalSettings,
    updateGlobalSettings,
    type WatchSource,
    type Capabilities,
    type WatchSourceStats,
    type EmailConfig,
    type GlobalWatchSettings,
  } from '$lib/api/watchSourcesApi';

  $: isAdmin = $user?.role === 'admin' || $user?.role === 'super_admin';
  // Which config carries password resets and invitations is a deployment-wide
  // credential decision, so it sits one tier above managing the configs.
  $: isSuperAdmin = $user?.role === 'super_admin';

  const TAB_LABEL_KEYS: Record<WatchSourcesTabId, string> = {
    sources: 'settings.watchSources.sourcesHeading',
    email: 'settings.emailNotifications.heading',
    global: 'settings.watchSources.globalHeading',
  };
  /** Deep-link support: the settings search can target the email or global tab. */
  export let initialTab: WatchSourcesTabId = 'sources';

  // string, not the id union: the Tabs component's bound activeId is string-typed.
  let activeTab: string = initialTab;
  let seenInitial = initialTab;
  function followInitialTab(requested: typeof initialTab) {
    if (requested === seenInitial) return;
    seenInitial = requested;
    activeTab = requested;
  }
  $: followInitialTab(initialTab);
  $: tabIds = watchSourcesTabs(isSuperAdmin);
  $: if (!tabIds.includes(activeTab as WatchSourcesTabId)) {
    activeTab = resolveWatchSourcesTab(activeTab as WatchSourcesTabId, tabIds);
  }
  $: tabItems = tabIds.map<TabItem>((id) => ({ id, label: $t(TAB_LABEL_KEYS[id]) }));

  let loading = true;
  let saving = false;
  let capabilities: Capabilities = {
    watch_source_enabled: true,
    local_enabled: false,
    fs_events_enabled: false,
    fs_events_mode: 'auto',
  };
  let sources: WatchSource[] = [];
  let statsMap: Record<string, WatchSourceStats> = {};
  let scope: 'own' | 'all' = 'own';
  let testingUuid: string | null = null;

  // modals
  let showSourceModal = false;
  let editingSource: WatchSource | null = null;
  let filesSource: WatchSource | null = null;
  let linksSource: WatchSource | null = null;

  // admin: email configs + global settings
  let emailConfigs: EmailConfig[] = [];
  let showEmailModal = false;
  let editingEmail: EmailConfig | null = null;
  let showEmailHelp = false;
  let globalSettings: GlobalWatchSettings | null = null;
  const confirmDialog = createConfirmDialog();
  const {
    isOpen: confirmOpen,
    title: confirmTitle,
    message: confirmMessage,
    confirmText: confirmLabel,
    variant: confirmVariant,
  } = confirmDialog;

  async function loadSources() {
    sources = await getWatchSources(scope);
    const entries = await Promise.all(
      sources.map(async (s) => {
        try {
          return [s.uuid, await getWatchSourceStats(s.uuid)] as const;
        } catch {
          return [s.uuid, null] as const;
        }
      })
    );
    statsMap = Object.fromEntries(entries.filter(([, v]) => v)) as Record<string, WatchSourceStats>;
  }

  /** A reload outside loadAll (scope switch, a scan event): it has no catch of its own, and a
   *  failure must not leave the previous scope's list showing under the new scope's label. */
  async function reloadSources() {
    try {
      await loadSources();
    } catch (err) {
      sources = [];
      statsMap = {};
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.loadFailed')));
    }
  }

  async function loadAll() {
    loading = true;
    try {
      capabilities = await getCapabilities();
      await loadSources();
      // Email configs and the global watch settings are super_admin endpoints
      // (`get_current_active_superuser`). Fetching them as a plain admin only
      // produced two swallowed 403s and a panel that looked empty rather than
      // forbidden, so don't ask for them unless the tier is right.
      if (isSuperAdmin) {
        emailConfigs = await getEmailConfigs().catch(() => []);
        globalSettings = await getGlobalSettings().catch(() => null);
      }
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.loadFailed')));
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    void loadAll();
    const onScan = () => void reloadSources();
    window.addEventListener('watch-source-scan', onScan);
    return () => window.removeEventListener('watch-source-scan', onScan);
  });

  function openCreate() {
    editingSource = null;
    showSourceModal = true;
  }
  function openEdit(s: WatchSource) {
    editingSource = s;
    showSourceModal = true;
  }
  async function handleSaved() {
    showSourceModal = false;
    editingSource = null;
    await loadSources();
  }

  async function toggleEnabled(s: WatchSource) {
    saving = true;
    const newVal = !s.is_enabled;
    sources = sources.map((x) => (x.uuid === s.uuid ? { ...x, is_enabled: newVal } : x));
    try {
      await updateWatchSource(s.uuid, { is_enabled: newVal });
    } catch (err) {
      sources = sources.map((x) => (x.uuid === s.uuid ? { ...x, is_enabled: !newVal } : x));
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.saveFailed')));
    } finally {
      saving = false;
    }
  }

  async function handleTest(s: WatchSource) {
    testingUuid = s.uuid;
    try {
      const res = await testWatchSource(s.uuid);
      if (res.success) toastStore.success(`${s.name}: ${res.message}`);
      else toastStore.error(`${s.name}: ${res.message}`, 6000);
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.testFailed')));
    } finally {
      testingUuid = null;
    }
  }

  async function handleScan(s: WatchSource) {
    try {
      await scanWatchSource(s.uuid);
      toastStore.success($t('settings.watchSources.scanStarted', { name: s.name }));
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.scanFailed')));
    }
  }

  function confirmDelete(s: WatchSource) {
    confirmDialog.request(
      $t('settings.watchSources.deleteConfirmTitle'),
      $t('settings.watchSources.deleteConfirmMessage', { name: s.name }),
      () => doDelete(s),
      { confirmText: $t('common.delete'), variant: 'danger' }
    );
  }
  async function doDelete(target: WatchSource) {
    try {
      await deleteWatchSource(target.uuid);
      toastStore.success($t('settings.watchSources.deleted'));
      await loadSources();
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.deleteFailed')));
    }
  }

  // admin email configs
  function openEmailCreate() {
    editingEmail = null;
    showEmailModal = true;
  }
  function openEmailEdit(c: EmailConfig) {
    editingEmail = c;
    showEmailModal = true;
  }
  async function handleEmailSaved() {
    showEmailModal = false;
    editingEmail = null;
    emailConfigs = await getEmailConfigs();
  }
  async function handleEmailTest(c: EmailConfig) {
    try {
      const res = await testEmailConfig(c.uuid);
      if (res.success) toastStore.success(`${c.name}: ${res.message}`);
      else toastStore.error(`${c.name}: ${res.message}`, 6000);
      emailConfigs = await getEmailConfigs();
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.testFailed')));
    }
  }
  function confirmDeleteEmailConfig(c: EmailConfig) {
    confirmDialog.request(
      $t('settings.emailNotifications.links.deleteConfigTitle'),
      $t('settings.emailNotifications.links.deleteConfigMessage', {
        name: c.name,
        count: c.linked_source_count ?? 0,
      }),
      () => doDeleteEmailConfig(c),
      { confirmText: $t('common.delete'), variant: 'danger' }
    );
  }
  async function doDeleteEmailConfig(target: EmailConfig) {
    try {
      await deleteEmailConfig(target.uuid);
      emailConfigs = emailConfigs.filter((x) => x.uuid !== target.uuid);
      toastStore.success($t('settings.emailNotifications.deleted'));
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('settings.emailNotifications.deleteFailed')));
    }
  }

  async function saveGlobalSettings() {
    if (!globalSettings) return;
    saving = true;
    try {
      globalSettings = await updateGlobalSettings(globalSettings);
      toastStore.success($t('settings.watchSources.settingsSaved'));
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('settings.watchSources.saveFailed')));
    } finally {
      saving = false;
    }
  }
</script>

{#if loading}
  <SettingsSkeleton variant="form" count={3} label={$t('common.loading')} />
{:else}
  {#if tabItems.length > 1}
    <Tabs
      sticky
      tabs={tabItems}
      bind:activeId={activeTab}
      ariaLabel={$t('settings.watchSources.title')}
    />
  {/if}

  <div
    id="tabpanel-sources"
    role={tabItems.length > 1 ? 'tabpanel' : undefined}
    aria-labelledby={tabItems.length > 1 ? 'tab-sources' : undefined}
    hidden={activeTab !== 'sources'}
  >
    {#if activeTab === 'sources'}
      {#if isAdmin}
        <div class="scope-toggle">
          <button
            class="btn"
            class:btn-primary={scope === 'own'}
            class:btn-secondary={scope !== 'own'}
            on:click={() => {
              scope = 'own';
              void reloadSources();
            }}
          >
            {$t('settings.watchSources.myScope')}
          </button>
          <button
            class="btn"
            class:btn-primary={scope === 'all'}
            class:btn-secondary={scope !== 'all'}
            on:click={() => {
              scope = 'all';
              void reloadSources();
            }}
          >
            {$t('settings.watchSources.allScope')}
          </button>
        </div>
      {/if}

      <div class="section-head">
        <h4>{$t('settings.watchSources.sourcesHeading')}</h4>
        <button class="btn btn-primary" on:click={openCreate}>
          + {$t('settings.watchSources.addSource')}
        </button>
      </div>

      {#if sources.length === 0}
        <EmptyState
          title={$t('settings.watchSources.emptyTitle')}
          description={$t('settings.watchSources.emptyDescription')}
        >
          <svelte:fragment slot="icon">
            <svg
              width="40"
              height="40"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="1.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z" />
              <circle cx="12" cy="12" r="3" />
            </svg>
          </svelte:fragment>
        </EmptyState>
      {:else}
        <div class="source-list">
          {#each sources as s (s.uuid)}
            <WatchSourceCard
              source={s}
              stats={statsMap[s.uuid]}
              {capabilities}
              {saving}
              testing={testingUuid === s.uuid}
              on:toggle={(e) => toggleEnabled(e.detail)}
              on:test={(e) => handleTest(e.detail)}
              on:scan={(e) => handleScan(e.detail)}
              on:edit={(e) => openEdit(e.detail)}
              on:delete={(e) => confirmDelete(e.detail)}
              on:files={(e) => (filesSource = e.detail)}
              on:notifications={(e) => (linksSource = e.detail)}
            />
          {/each}
        </div>
      {/if}
    {/if}
  </div>

  {#if isSuperAdmin}
    <div
      id="tabpanel-email"
      role="tabpanel"
      aria-labelledby="tab-email"
      hidden={activeTab !== 'email'}
    >
      {#if activeTab === 'email'}
        <EmailConfigList
          configs={emailConfigs}
          showHelp={showEmailHelp}
          on:create={openEmailCreate}
          on:edit={(e) => openEmailEdit(e.detail)}
          on:test={(e) => handleEmailTest(e.detail)}
          on:delete={(e) => confirmDeleteEmailConfig(e.detail)}
          on:toggleHelp={() => (showEmailHelp = !showEmailHelp)}
        />
      {/if}
    </div>

    <div
      id="tabpanel-global"
      role="tabpanel"
      aria-labelledby="tab-global"
      hidden={activeTab !== 'global'}
    >
      {#if activeTab === 'global' && globalSettings}
        <GlobalWatchSettingsForm
          bind:settings={globalSettings}
          {saving}
          on:save={saveGlobalSettings}
        />
      {/if}
    </div>
  {/if}
{/if}

<WatchSourceModal
  bind:show={showSourceModal}
  {editingSource}
  {capabilities}
  on:saved={handleSaved}
  on:close={() => {
    showSourceModal = false;
    editingSource = null;
  }}
/>

<EmailConfigModal
  bind:show={showEmailModal}
  editingConfig={editingEmail}
  on:saved={handleEmailSaved}
  on:close={() => {
    showEmailModal = false;
    editingEmail = null;
  }}
/>

<WatchSourceFilesModal
  show={filesSource !== null}
  source={filesSource}
  on:changed={loadSources}
  on:close={() => (filesSource = null)}
/>

<WatchSourceEmailLinksModal
  show={linksSource !== null}
  source={linksSource}
  on:close={() => (linksSource = null)}
/>

<ConfirmationModal
  bind:isOpen={$confirmOpen}
  title={$confirmTitle}
  message={$confirmMessage}
  confirmText={$confirmLabel}
  variant={$confirmVariant}
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>

<style>
  .scope-toggle {
    display: flex;
    gap: var(--space-2);
    margin-bottom: var(--space-4);
  }
  .section-head {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin: var(--space-2) 0 var(--space-3);
  }
  .section-head h4 {
    margin: 0;
    font-size: var(--settings-card-title-size);
  }
  .source-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-2-5);
  }
</style>
