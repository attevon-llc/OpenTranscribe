<script lang="ts">
  import { onMount } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import FormField from '$components/ui/FormField.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import ServiceAccountTokens from '$components/settings/ServiceAccountTokens.svelte';
  import ServiceTokenSecretModal from '$components/settings/ServiceTokenSecretModal.svelte';
  import { ServiceAccountsApi, type ServiceAccount } from '$lib/api/serviceTokens';
  import { formatDateTime } from '$lib/utils/formatting';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { t, locale } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  /**
   * Service accounts and their scoped, revocable tokens (`/api/admin/service-accounts`,
   * issue #1393). The plaintext token is held only in `secret`, shown once in a modal, and
   * dropped when the modal closes.
   */
  let accounts: ServiceAccount[] = [];
  let nextCursor: string | null = null;
  let loading = false;
  let newName = '';
  let creating = false;
  let expanded: string | null = null;
  let secret: string | null = null;

  onMount(() => load(false));

  async function load(more: boolean) {
    loading = true;
    try {
      const page = await ServiceAccountsApi.list(more ? nextCursor : null);
      accounts = more ? [...accounts, ...page.items] : page.items;
      nextCursor = page.next_cursor ?? null;
    } catch (err: unknown) {
      if (!more) accounts = [];
      toastStore.error(getErrorMessage(err, $t('settings.serviceTokens.loadFailed')));
    } finally {
      loading = false;
    }
  }

  async function createAccount() {
    const name = newName.trim();
    if (!name) return;
    creating = true;
    try {
      const account = await ServiceAccountsApi.create(name);
      newName = '';
      toastStore.success($t('settings.serviceTokens.toast.accountCreated'));
      await load(false);
      expanded = account.uuid;
    } catch (err: unknown) {
      toastStore.error(
        getErrorMessage(err, $t('settings.serviceTokens.toast.accountCreateFailed'))
      );
    } finally {
      creating = false;
    }
  }

  const toggle = (uuid: string) => (expanded = expanded === uuid ? null : uuid);
</script>

<div class="settings-panel">
  <div class="settings-info-box">
    <strong>{$t('settings.serviceTokens.infoTitle')}</strong>
    <p>{$t('settings.serviceTokens.infoDescription')}</p>
    <p class="manage-note">{$t('settings.serviceTokens.manageAccountInUsers')}</p>
  </div>

  <form class="add-account" on:submit|preventDefault={createAccount}>
    <FormField
      id="svc-account-name"
      label={$t('settings.serviceTokens.accountName')}
      labelSize="sm"
    >
      <input
        id="svc-account-name"
        type="text"
        maxlength="255"
        bind:value={newName}
        placeholder={$t('settings.serviceTokens.accountNamePlaceholder')}
      />
    </FormField>
    <button type="submit" class="btn btn-primary" disabled={!newName.trim() || creating}>
      {$t('settings.serviceTokens.createAccount')}
    </button>
  </form>

  <h4 class="section-title">{$t('settings.serviceTokens.accountsTitle')}</h4>

  {#if loading && accounts.length === 0}
    <SettingsSkeleton variant="rows" count={2} label={$t('common.loading')} />
  {:else if accounts.length === 0}
    <EmptyState
      title={$t('settings.serviceTokens.emptyAccountsTitle')}
      description={$t('settings.serviceTokens.emptyAccountsDescription')}
      padding="32px 16px"
    />
  {:else}
    <ul class="accounts">
      {#each accounts as account (account.uuid)}
        <li class="account" data-testid="service-account">
          <button
            type="button"
            class="account-head"
            aria-expanded={expanded === account.uuid}
            on:click={() => toggle(account.uuid)}
          >
            <strong>{account.name}</strong>
            {#if !account.is_active}
              <Badge variant="warning">{$t('settings.serviceTokens.accountInactive')}</Badge>
            {/if}
            <span class="meta">
              {$t('settings.serviceTokens.lastUsed')}:
              {account.last_used_at
                ? formatDateTime(account.last_used_at, '—', $locale)
                : $t('settings.serviceTokens.neverUsed')}
            </span>
            <Badge variant="info">{account.active_token_count}</Badge>
          </button>
          {#if expanded === account.uuid}
            <div class="account-body">
              <ServiceAccountTokens
                {account}
                onSecret={(token) => (secret = token)}
                onChanged={() => load(false)}
              />
            </div>
          {/if}
        </li>
      {/each}
    </ul>
    {#if nextCursor}
      <button
        type="button"
        class="btn btn-secondary"
        disabled={loading}
        on:click={() => load(true)}
      >
        {$t('common.loadMore')}
      </button>
    {/if}
  {/if}
</div>

<ServiceTokenSecretModal token={secret} onClose={() => (secret = null)} />

<style>
  .settings-panel {
    max-width: 900px;
  }

  .manage-note {
    color: var(--text-secondary);
  }

  .add-account {
    display: flex;
    align-items: flex-end;
    gap: var(--space-3);
    margin-bottom: var(--space-5);
  }

  .add-account :global(.form-field) {
    flex: 1;
  }

  .add-account :global(.form-field input) {
    width: 100%;
  }

  .section-title {
    font-size: var(--settings-card-title-size);
    font-weight: var(--font-weight-semibold);
    margin: 0 0 var(--space-3);
  }

  .accounts {
    list-style: none;
    margin: 0 0 var(--space-3);
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .account {
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--color-bg-secondary);
  }

  .account-head {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    width: 100%;
    padding: var(--space-3);
    background: none;
    border: none;
    color: var(--text-color);
    text-align: start;
    cursor: pointer;
  }

  .meta {
    margin-inline-start: auto;
    font-size: var(--settings-badge-size);
    color: var(--text-secondary);
  }

  .account-body {
    padding: var(--space-3);
    border-top: 1px solid var(--border-color);
  }
</style>
