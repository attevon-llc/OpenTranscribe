<script lang="ts">
  import { onMount } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import type { BadgeVariant } from '$components/ui/Badge.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import ServiceTokenCreateModal from '$components/settings/ServiceTokenCreateModal.svelte';
  import ServiceTokenRotateModal from '$components/settings/ServiceTokenRotateModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { formatDateTime } from '$lib/utils/formatting';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    ServiceAccountsApi,
    type ServiceAccount,
    type ServiceToken,
    type ServiceTokenCreateRequest,
    type ServiceTokenRotateRequest,
    type ServiceTokenStatus,
  } from '$lib/api/serviceTokens';
  import { t, locale } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  /** Token table for one service account. Secrets leave through `onSecret`, once. */
  export let account: ServiceAccount;
  export let onSecret: (token: string) => void;
  export let onChanged: () => void = () => {};

  const STATUS_KEY: Record<ServiceTokenStatus, string> = {
    active: 'settings.serviceTokens.statusActive',
    expiring_soon: 'settings.serviceTokens.statusExpiringSoon',
    expired: 'settings.serviceTokens.statusExpired',
    revoked: 'settings.serviceTokens.statusRevoked',
    rotated: 'settings.serviceTokens.statusRotated',
  };
  const STATUS_VARIANT: Record<ServiceTokenStatus, BadgeVariant> = {
    active: 'success',
    expiring_soon: 'warning',
    expired: 'error',
    revoked: 'error',
    rotated: 'info',
  };

  let tokens: ServiceToken[] = [];
  let nextCursor: string | null = null;
  let loading = false;
  let showCreate = false;
  let rotating: ServiceToken | null = null;
  let busy = false;

  const confirmDialog = createConfirmDialog();
  const {
    isOpen: confirmOpen,
    title: confirmTitle,
    message: confirmMessage,
    confirmText: confirmLabel,
    variant: confirmVariant,
  } = confirmDialog;

  onMount(() => load(false));

  async function load(more: boolean) {
    loading = true;
    try {
      const page = await ServiceAccountsApi.listTokens(account.uuid, more ? nextCursor : null);
      tokens = more ? [...tokens, ...page.items] : page.items;
      nextCursor = page.next_cursor ?? null;
    } catch (err: unknown) {
      if (!more) tokens = [];
      toastStore.error(getErrorMessage(err, $t('settings.serviceTokens.loadFailed')));
    } finally {
      loading = false;
    }
  }

  async function reload() {
    await load(false);
    onChanged();
  }

  async function create(payload: ServiceTokenCreateRequest) {
    busy = true;
    try {
      const created = await ServiceAccountsApi.createToken(account.uuid, payload);
      showCreate = false;
      onSecret(created.token);
      await reload();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.serviceTokens.toast.createFailed')));
    } finally {
      busy = false;
    }
  }

  async function rotate(payload: ServiceTokenRotateRequest) {
    if (!rotating) return;
    busy = true;
    try {
      const created = await ServiceAccountsApi.rotateToken(account.uuid, rotating.uuid, payload);
      rotating = null;
      onSecret(created.token);
      toastStore.success($t('settings.serviceTokens.toast.rotated'));
      await reload();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.serviceTokens.toast.rotateFailed')));
    } finally {
      busy = false;
    }
  }

  function askRevoke(token: ServiceToken) {
    confirmDialog.request(
      $t('settings.serviceTokens.revokeTitle'),
      $t('settings.serviceTokens.revokeMessage', { name: token.name }),
      () => revoke(token),
      { confirmText: $t('settings.serviceTokens.revoke') }
    );
  }

  async function revoke(token: ServiceToken) {
    try {
      await ServiceAccountsApi.revokeToken(account.uuid, token.uuid);
      toastStore.success($t('settings.serviceTokens.toast.revoked'));
      await reload();
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('settings.serviceTokens.toast.revokeFailed')));
    }
  }

  const canAct = (token: ServiceToken) =>
    token.display_status === 'active' || token.display_status === 'expiring_soon';
</script>

<div class="tokens">
  <div class="toolbar">
    <h4>{$t('settings.serviceTokens.tokensTitle')}</h4>
    <button
      type="button"
      class="btn btn-primary token-btn-row"
      disabled={!account.is_active}
      on:click={() => (showCreate = true)}
    >
      {$t('settings.serviceTokens.addToken')}
    </button>
  </div>

  {#if loading && tokens.length === 0}
    <SettingsSkeleton variant="rows" count={2} label={$t('common.loading')} />
  {:else if tokens.length > 0}
    <div class="token-table-wrap">
      <table class="token-table">
        <thead>
          <tr>
            <th>{$t('settings.serviceTokens.tokenName')}</th>
            <th>{$t('settings.serviceTokens.scopes')}</th>
            <th>{$t('settings.serviceTokens.status')}</th>
            <th>{$t('settings.serviceTokens.expires')}</th>
            <th>{$t('settings.serviceTokens.lastUsed')}</th>
            <th class="token-actions-col">{$t('common.actions')}</th>
          </tr>
        </thead>
        <tbody>
          {#each tokens as token (token.uuid)}
            <tr data-testid="service-token-row">
              <td>{token.name}</td>
              <td class="scope-cell">
                {#each token.scopes as scope (scope)}<code dir="ltr">{scope}</code>{/each}
              </td>
              <td>
                <Badge variant={STATUS_VARIANT[token.display_status]}>
                  {$t(STATUS_KEY[token.display_status])}
                </Badge>
              </td>
              <td>{formatDateTime(token.expires_at, '—', $locale)}</td>
              <td>
                {token.last_used_at
                  ? formatDateTime(token.last_used_at, '—', $locale)
                  : $t('settings.serviceTokens.neverUsed')}
              </td>
              <td class="token-actions-col">
                {#if canAct(token)}
                  <button
                    type="button"
                    class="btn btn-secondary token-btn-row"
                    on:click={() => (rotating = token)}
                  >
                    {$t('settings.serviceTokens.rotate')}
                  </button>
                  <button
                    type="button"
                    class="btn btn-danger token-btn-row"
                    on:click={() => askRevoke(token)}
                  >
                    {$t('settings.serviceTokens.revoke')}
                  </button>
                {/if}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    {#if nextCursor}
      <button
        type="button"
        class="btn btn-secondary token-btn-row"
        disabled={loading}
        on:click={() => load(true)}
      >
        {$t('common.loadMore')}
      </button>
    {/if}
  {/if}
</div>

<ServiceTokenCreateModal
  isOpen={showCreate}
  {busy}
  onClose={() => (showCreate = false)}
  onSubmit={create}
/>
<ServiceTokenRotateModal
  token={rotating}
  {busy}
  onClose={() => (rotating = null)}
  onSubmit={rotate}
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
  .toolbar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: var(--space-3);
  }

  .toolbar h4 {
    margin: 0;
    font-size: var(--settings-help-size);
  }

  .scope-cell {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
  }

  .scope-cell code {
    font-family: var(--font-mono);
    font-size: var(--settings-badge-size);
    background: var(--color-bg-secondary);
    border-radius: var(--radius-sm);
    padding: 0 var(--space-1);
  }
</style>
