<script lang="ts">
  import { onMount } from 'svelte';
  import {
    AuthConfigApi,
    AUTH_CONFIG_CATEGORIES,
    type AuthConfigAuditResponse,
    type AuthConfigCategory,
  } from '$lib/api/authConfig';
  import { toastStore } from '$stores/app/toast';
  import { t, locale } from '$stores/app/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { formatAuditTimestamp } from '$lib/utils/formatting';
  import EmptyState from '$components/ui/EmptyState.svelte';

  /**
   * Who changed which auth setting, when, and from where.
   *
   * This reads `auth_config_audit` (Postgres) — a different source from the
   * "Audit Log" screen, which streams security events out of OpenSearch and does
   * not carry configuration changes at all.
   */

  /** Page size. The endpoint caps `limit` server-side (see AUTH_CONFIG_AUDIT_MAX_LIMIT). */
  const PAGE_SIZE = 100;

  /** Category label keys — the five tab categories reuse the tab labels. */
  const CATEGORY_LABEL_KEYS: Record<AuthConfigCategory, string> = {
    local: 'settings.authentication.tab.local',
    password_policy: 'settings.authAudit.category.passwordPolicy',
    mfa: 'settings.authAudit.category.mfa',
    lockout: 'settings.authAudit.category.lockout',
    session: 'settings.authentication.tab.session',
    ldap: 'settings.authentication.tab.ldap',
    oidc: 'settings.authentication.tab.oidc',
    pki: 'settings.authentication.tab.pki',
    proxy: 'settings.authentication.tab.proxy',
    saml: 'settings.authentication.tab.saml',
    banner: 'settings.authAudit.category.banner',
  };

  let category: AuthConfigCategory = 'local';
  let entries: AuthConfigAuditResponse[] = [];
  let loading = false;
  let loadingMore = false;
  /** Where the next page starts; `null` once the whole log is loaded. */
  let nextCursor: string | null = null;

  $: categoryOptions = AUTH_CONFIG_CATEGORIES.map((value) => ({
    value,
    label: $t(CATEGORY_LABEL_KEYS[value]),
  }));

  // Render the actor column only once the API actually sends an actor.
  $: hasActor = entries.some((entry) => !!entry.changed_by_email);

  onMount(loadEntries);

  async function loadEntries() {
    loading = true;
    try {
      const result = await AuthConfigApi.getAuditLog(category, PAGE_SIZE);
      entries = result.items;
      nextCursor = result.next_cursor;
    } catch (error: unknown) {
      console.error(`Failed to load auth config audit log for ${category}:`, error);
      toastStore.error(getErrorMessage(error, $t('settings.authAudit.loadFailed')));
      entries = [];
      nextCursor = null;
    } finally {
      loading = false;
    }
  }

  async function loadMore() {
    if (loadingMore || nextCursor === null) return;
    loadingMore = true;
    try {
      const result = await AuthConfigApi.getAuditLog(category, PAGE_SIZE, nextCursor);
      entries = [...entries, ...result.items];
      nextCursor = result.next_cursor;
    } catch (error: unknown) {
      console.error('Failed to load more auth config audit entries:', error);
      toastStore.error(getErrorMessage(error, $t('settings.authAudit.loadFailed')));
    } finally {
      loadingMore = false;
    }
  }

  function handleCategoryChange() {
    entries = [];
    void loadEntries();
  }

  function changeTypeLabel(changeType: string): string {
    const key = `settings.authAudit.changeType.${changeType}`;
    const label = $t(key);
    // i18next echoes the key back when it is missing; show the raw value instead
    // of a dotted key if the backend ever adds a new change type.
    return label === key ? changeType : label;
  }

  function displayValue(value: string | null): string {
    return value === null || value === '' ? '—' : value;
  }
</script>

<div class="audit-panel">
  <p class="settings-panel-text">{$t('settings.authAudit.description')}</p>

  <div class="controls">
    <label class="category-label" for="auth-audit-category">
      <span class="label-text">{$t('settings.authAudit.category.label')}</span>
      <select id="auth-audit-category" bind:value={category} on:change={handleCategoryChange}>
        {#each categoryOptions as option (option.value)}
          <option value={option.value}>{option.label}</option>
        {/each}
      </select>
    </label>
    <button
      type="button"
      class="btn btn-secondary btn-sm"
      on:click={loadEntries}
      disabled={loading}
    >
      {$t('settings.authAudit.refresh')}
    </button>
  </div>

  {#if loading}
    <p class="settings-panel-text">{$t('settings.authAudit.loading')}</p>
  {:else if entries.length === 0}
    <EmptyState
      title={$t('settings.authAudit.empty')}
      description={$t('settings.authAudit.emptyDescription')}
      padding="1.5rem"
    />
  {:else}
    <div class="table-scroll">
      <table class="audit-table">
        <thead>
          <tr>
            <th>{$t('settings.authAudit.time')}</th>
            <th>{$t('settings.authAudit.key')}</th>
            <th>{$t('settings.authAudit.change')}</th>
            {#if hasActor}
              <th>{$t('settings.authAudit.actor')}</th>
            {/if}
            <th>{$t('settings.authAudit.oldValue')}</th>
            <th>{$t('settings.authAudit.newValue')}</th>
            <th>{$t('settings.authAudit.ip')}</th>
          </tr>
        </thead>
        <tbody>
          {#each entries as entry (entry.uuid)}
            <tr>
              <td class="mono" dir="ltr">
                {formatAuditTimestamp(entry.created_at, $locale, { withYear: true })}
              </td>
              <td class="mono">{entry.config_key}</td>
              <td>
                <span class="change-type {entry.change_type}">
                  {changeTypeLabel(entry.change_type)}
                </span>
              </td>
              {#if hasActor}
                <td>{entry.changed_by_email || '—'}</td>
              {/if}
              <td class="value">{displayValue(entry.old_value)}</td>
              <td class="value">{displayValue(entry.new_value)}</td>
              <td class="mono">{entry.ip_address || '—'}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>

    {#if nextCursor !== null}
      <div class="more-actions">
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          on:click={loadMore}
          disabled={loadingMore}
        >
          {loadingMore ? $t('settings.authAudit.loading') : $t('settings.authAudit.loadMore')}
        </button>
      </div>
    {/if}
  {/if}

  <p class="settings-panel-text settings-panel-note panel-note">
    {$t('settings.authAudit.redactionNote')}
  </p>
</div>

<style>
  .audit-panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .panel-note {
    background: var(--color-bg-secondary);
  }

  .controls {
    display: flex;
    align-items: flex-end;
    gap: var(--space-3);
    flex-wrap: wrap;
  }

  .category-label {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
  }

  .label-text {
    color: var(--text-secondary);
    font-size: var(--settings-badge-size);
  }

  select {
    padding: var(--space-1) var(--space-1-5);
    font-size: var(--settings-badge-size);
    min-width: 12rem;
    height: 1.75rem;
  }

  .table-scroll {
    overflow: auto;
    max-height: 420px;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    -webkit-overflow-scrolling: touch;
  }

  .audit-table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--settings-badge-size);
  }

  .audit-table th,
  .audit-table td {
    padding: var(--space-1-5) var(--space-2);
    text-align: start;
    border-bottom: 1px solid var(--border-color);
    color: var(--text-color);
    white-space: nowrap;
  }

  .audit-table th {
    position: sticky;
    top: 0;
    z-index: var(--z-base);
    background: var(--color-bg-secondary);
    font-weight: var(--font-weight-semibold);
    font-size: var(--settings-badge-size);
    text-transform: uppercase;
    letter-spacing: 0.025em;
    color: var(--text-secondary);
  }

  .audit-table tbody tr:hover {
    background: var(--color-bg-secondary);
  }

  .mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    font-size: var(--settings-badge-size);
    color: var(--text-secondary);
  }

  .value {
    max-width: 18rem;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .change-type {
    padding: var(--space-0-5) var(--space-1-5);
    border-radius: var(--radius-sm);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-semibold);
    text-transform: uppercase;
    letter-spacing: 0.025em;
    background: rgba(var(--accent-rgb), 0.15);
    color: var(--info-text);
  }

  .change-type.create {
    background: rgba(var(--success-color-rgb), 0.15);
    color: var(--success-text);
  }

  .change-type.delete {
    background: rgba(var(--error-color-rgb), 0.15);
    color: var(--error-text);
  }

  .more-actions {
    display: flex;
    justify-content: center;
  }

  @media (max-width: 768px) {
    .controls {
      flex-direction: column;
      align-items: stretch;
    }

    select,
    .btn-secondary {
      width: 100%;
      min-height: 44px;
      height: auto;
      font-size: var(--font-size-base);
    }
  }
</style>
