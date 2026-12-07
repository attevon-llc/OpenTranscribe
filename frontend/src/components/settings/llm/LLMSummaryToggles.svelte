<script lang="ts">
  /**
   * The AI summary switches under the connection list: the user's own "generate a summary after
   * each transcription" preference and, for an administrator, the deployment-wide switch. Each
   * saves on change and rolls back (with the server's reason) when the server refuses.
   */
  import { onMount } from 'svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { UserSettingsApi } from '$lib/api/userSettings';
  import { AdminSettingsApi } from '$lib/api/adminSettings';

  export let isAdmin = false;

  let autoSummaryEnabled = true;
  let autoSummaryLoading = false;
  let systemSummaryEnabled = true;
  let systemSummaryLoading = false;

  onMount(async () => {
    try {
      const res = await UserSettingsApi.getAiSummaryPreference();
      autoSummaryEnabled = res.ai_summary_enabled;
      // Every user gets the deployment switch here; the admin route is for writing it.
      systemSummaryEnabled = res.system_enabled ?? true;
    } catch (err) {
      console.warn('Failed to load auto-summary setting:', err);
    }
  });

  async function saveAutoSummary() {
    autoSummaryLoading = true;
    try {
      const res = await UserSettingsApi.setAiSummaryPreference(autoSummaryEnabled);
      autoSummaryEnabled = res.ai_summary_enabled;
      toastStore.success(res.message ?? '', 3000);
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('common.error')), 5000);
      autoSummaryEnabled = !autoSummaryEnabled; // rollback
    } finally {
      autoSummaryLoading = false;
    }
  }

  async function saveSystemSummary() {
    systemSummaryLoading = true;
    try {
      const res = await AdminSettingsApi.setSystemAiSummary(systemSummaryEnabled);
      systemSummaryEnabled = res.ai_summary_enabled;
      const state = systemSummaryEnabled ? $t('common.enabled') : $t('common.disabled');
      toastStore.success(`${$t('settings.llm.systemSummary')}: ${state}`, 3000);
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('common.error')), 5000);
      systemSummaryEnabled = !systemSummaryEnabled; // rollback
    } finally {
      systemSummaryLoading = false;
    }
  }
</script>

<div class="auto-summary-section">
  <div class="section-header">
    <h4>
      <MenuIcon name="clipboard" size={16} />
      {$t('settings.llm.autoSummarySection')}
    </h4>
  </div>

  <div class="summary-toggle-row">
    <div class="toggle-info">
      <span class="toggle-title" id="auto-summary-title">{$t('settings.llm.autoSummary')}</span>
      <span class="toggle-desc">{$t('settings.llm.autoSummaryDesc')}</span>
    </div>
    <div class="toggle-label">
      <Toggle
        id="auto-summary-toggle"
        labelledby="auto-summary-title"
        checked={autoSummaryEnabled}
        onchange={(v) => {
          autoSummaryEnabled = v;
          void saveAutoSummary();
        }}
        disabled={autoSummaryLoading || (!systemSummaryEnabled && !isAdmin)}
      />
    </div>
  </div>

  {#if !autoSummaryEnabled}
    <div class="summary-hint">{$t('settings.llm.autoSummaryDisabledHint')}</div>
  {/if}

  {#if !systemSummaryEnabled && !isAdmin}
    <div class="summary-hint warning">{$t('settings.llm.systemSummaryDisabledHint')}</div>
  {/if}

  {#if isAdmin}
    <div class="summary-toggle-row admin-toggle">
      <div class="toggle-info">
        <span class="toggle-title" id="system-summary-title">
          {$t('settings.llm.systemSummary')}
          <span class="admin-badge">{$t('settings.sharing.adminBadge')}</span>
        </span>
        <span class="toggle-desc">{$t('settings.llm.systemSummaryDesc')}</span>
      </div>
      <div class="toggle-label">
        <Toggle
          id="system-summary-toggle"
          labelledby="system-summary-title"
          checked={systemSummaryEnabled}
          onchange={(v) => {
            systemSummaryEnabled = v;
            void saveSystemSummary();
          }}
          disabled={systemSummaryLoading}
        />
      </div>
    </div>

    {#if !systemSummaryEnabled}
      <div class="summary-hint warning">{$t('settings.llm.systemSummaryDisabledWarning')}</div>
    {/if}
  {/if}
</div>

<style>
  .auto-summary-section {
    margin-top: var(--space-8);
    padding-top: var(--space-4);
  }

  .section-header h4 {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin: 0 0 var(--space-4);
    font-size: var(--font-size-lg);
  }

  .summary-toggle-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-background);
    margin-bottom: var(--space-2);
  }

  .summary-toggle-row.admin-toggle {
    border-color: var(--warning-color);
    background: rgba(var(--warning-color-rgb), 0.04);
    margin-top: var(--space-4);
  }

  :global([data-theme='dark']) .summary-toggle-row.admin-toggle {
    background: rgba(var(--warning-color-rgb), 0.08);
  }

  .toggle-info {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    flex: 1;
    min-width: 0;
  }

  .toggle-title {
    font-weight: var(--font-weight-medium);
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }

  .toggle-desc {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    line-height: 1.4;
  }

  .toggle-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .admin-badge {
    display: inline-flex;
    align-items: center;
    padding: 1px var(--space-1-5);
    border-radius: var(--radius-xl);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-semibold);
    text-transform: uppercase;
    letter-spacing: 0.5px;
    background: rgba(var(--warning-color-rgb), 0.12);
    color: var(--warning-text);
    margin-inline-start: var(--space-2);
    vertical-align: middle;
  }

  :global([data-theme='dark']) .admin-badge {
    background: rgba(var(--warning-color-rgb), 0.2);
  }

  .summary-hint {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    padding: var(--space-2) var(--space-4);
    background: var(--surface-color);
    border-radius: var(--radius-sm);
    margin-bottom: var(--space-2);
    line-height: 1.4;
  }

  .summary-hint.warning {
    color: var(--warning-text);
    background: rgba(var(--warning-color-rgb), 0.08);
    border-inline-start: 3px solid var(--warning-color);
  }
</style>
