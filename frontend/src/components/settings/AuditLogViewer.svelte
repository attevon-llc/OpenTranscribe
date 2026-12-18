<script lang="ts">
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import AuditContentAccessToggle from '$components/settings/AuditContentAccessToggle.svelte';
  import AuditIntegrityStatus from '$components/settings/AuditIntegrityStatus.svelte';
  import AuditLogFilters from '$components/settings/audit/AuditLogFilters.svelte';
  import AuditLogTable from '$components/settings/audit/AuditLogTable.svelte';
  import {
    emptyAuditFilters,
    type AuditFilterState,
  } from '$components/settings/audit/auditFilters';
  import { onMount } from 'svelte';
  import { AdminApi, type AuditLogEntry } from '$lib/api/admin';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import RegistryFields from '$components/settings/RegistryFields.svelte';

  let auditLogs: AuditLogEntry[] = [];
  let loading = false;
  let loadingMore = false;
  const backendNotReady = false; // Backend is fully implemented
  let totalLogs = 0;
  let nextCursor: string | null = null;
  $: hasMore = nextCursor !== null;
  const PAGE_SIZE = 50;
  let filters: AuditFilterState = emptyAuditFilters();

  const eventTypeKeys: { value: string; key: string }[] = [
    { value: 'auth.login.success', key: 'settings.auditLog.events.loginSuccess' },
    { value: 'auth.login.failure', key: 'settings.auditLog.events.loginFailure' },
    { value: 'auth.logout', key: 'settings.auditLog.events.logout' },
    { value: 'auth.mfa.setup', key: 'settings.auditLog.events.mfaSetup' },
    { value: 'auth.mfa.verify', key: 'settings.auditLog.events.mfaVerify' },
    { value: 'auth.mfa.disable', key: 'settings.auditLog.events.mfaDisable' },
    { value: 'auth.password.change', key: 'settings.auditLog.events.passwordChange' },
    { value: 'auth.account.lockout', key: 'settings.auditLog.events.accountLockout' },
    { value: 'auth.account.unlock', key: 'settings.auditLog.events.accountUnlock' },
    { value: 'auth.token.refresh', key: 'settings.auditLog.events.tokenRefresh' },
    { value: 'auth.session.created', key: 'settings.auditLog.events.sessionCreated' },
    { value: 'admin.user.create', key: 'settings.auditLog.events.userCreate' },
    { value: 'admin.user.update', key: 'settings.auditLog.events.userUpdate' },
    { value: 'admin.user.delete', key: 'settings.auditLog.events.userDelete' },
    { value: 'admin.role.change', key: 'settings.auditLog.events.roleChange' },
    { value: 'admin.settings.change', key: 'settings.auditLog.events.settingsChange' },
    { value: 'admin.service_account.create', key: 'settings.auditLog.events.serviceAccountCreate' },
    { value: 'admin.service_token.create', key: 'settings.auditLog.events.serviceTokenCreate' },
    { value: 'admin.service_token.rotate', key: 'settings.auditLog.events.serviceTokenRotate' },
    { value: 'admin.service_token.revoke', key: 'settings.auditLog.events.serviceTokenRevoke' },
    { value: 'auth.service_token.refused', key: 'settings.auditLog.events.serviceTokenRefused' },
  ];
  $: eventTypes = eventTypeKeys.map((et) => ({ value: et.value, label: $t(et.key) }));

  onMount(async () => {
    await loadAuditLogs();
  });

  const queryParams = () => ({
    start_date: filters.startDate || undefined,
    end_date: filters.endDate || undefined,
    event_type: filters.eventType || undefined,
    outcome: filters.outcome || undefined,
  });

  async function loadAuditLogs() {
    loading = true;
    try {
      const result = await AdminApi.getAuditLogs({ ...queryParams(), limit: PAGE_SIZE });
      auditLogs = result.logs;
      totalLogs = result.total;
      nextCursor = result.next_cursor;
    } catch (error) {
      console.error('Failed to load audit logs:', error);
      toastStore.error($t('settings.auditLog.loadError'));
    } finally {
      loading = false;
    }
  }

  async function loadMoreLogs() {
    if (loadingMore || !hasMore) return;
    loadingMore = true;
    try {
      const result = await AdminApi.getAuditLogs({
        ...queryParams(),
        limit: PAGE_SIZE,
        cursor: nextCursor ?? undefined,
      });
      auditLogs = [...auditLogs, ...result.logs];
      totalLogs = result.total;
      nextCursor = result.next_cursor;
    } catch (error) {
      console.error('Failed to load more audit logs:', error);
    } finally {
      loadingMore = false;
    }
  }

  async function exportLogs(event: CustomEvent<'csv' | 'json'>) {
    const format = event.detail;
    try {
      const blob = await AdminApi.exportAuditLogs(
        format,
        filters.startDate || undefined,
        filters.endDate || undefined
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `audit-logs-${new Date().toISOString().split('T')[0]}.${format}`;
      a.click();
      URL.revokeObjectURL(url);
      toastStore.success($t('settings.auditLog.exportSuccess', { format: format.toUpperCase() }));
    } catch (error) {
      console.error('Failed to export audit logs:', error);
      toastStore.error($t('settings.auditLog.exportError'));
    }
  }
  const REGISTRY_NAMES = ['AUDIT_LOG_RETENTION_DAYS'];
</script>

<div class="audit-log-viewer">
  {#if backendNotReady}
    <div class="coming-soon">
      <div class="coming-soon-icon" aria-hidden="true"><MenuIcon name="clipboard" size="xl" /></div>
      <h3>{$t('settings.auditLog.viewerTitle')}</h3>
      <p>{$t('settings.auditLog.comingSoonDesc')}</p>
      <p class="note">
        <strong>{$t('settings.auditLog.noteLabel')}</strong>
        {$t('settings.auditLog.comingSoonNote')}
      </p>
    </div>
  {:else}
    <RegistryFields names={REGISTRY_NAMES} />
    <AuditContentAccessToggle />
    <AuditIntegrityStatus />
    <AuditLogFilters
      bind:filters
      {eventTypes}
      on:apply={loadAuditLogs}
      on:clear={loadAuditLogs}
      on:export={exportLogs}
    />
    <AuditLogTable
      logs={auditLogs}
      total={totalLogs}
      {loading}
      {loadingMore}
      on:loadmore={loadMoreLogs}
    />
  {/if}
</div>

<style>
  .audit-log-viewer {
    padding: var(--space-2);
    font-size: var(--settings-help-size);
  }

  /* Coming Soon Section Styles */
  .coming-soon {
    text-align: center;
    padding: var(--space-6);
    background: var(--surface-color);
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
  }

  .coming-soon-icon {
    display: flex;
    justify-content: center;
    color: var(--text-secondary);
    margin-bottom: var(--space-2);
  }

  .coming-soon h3 {
    margin: 0 0 var(--space-2) 0;
    font-size: var(--settings-card-title-size);
    color: var(--text-color);
  }

  .coming-soon p {
    color: var(--text-secondary);
    margin: var(--space-1) 0;
    font-size: var(--settings-help-size);
  }

  .note {
    background: var(--color-info-bg);
    border: 1px solid var(--color-info-border);
    border-radius: var(--radius-sm);
    padding: var(--space-3);
    margin-top: var(--space-3);
    text-align: start;
    font-size: var(--settings-badge-size);
  }

  .note strong {
    color: var(--info-text);
  }
</style>
