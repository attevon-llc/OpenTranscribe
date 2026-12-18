<script lang="ts">
  import { formatDateTime } from '$lib/utils/formatting';
  import { createEventDispatcher, onMount } from 'svelte';
  import { t, locale } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { getErrorMessage } from '$lib/utils/apiError';
  import Badge from '$components/ui/Badge.svelte';
  import { UserApprovalsApi, isAlreadyDecided, type PendingAccount } from '$lib/api/userApprovals';

  /**
   * The account-approval queue (`GET /admin/user-approvals`, admin tier).
   *
   * Only fills while a super_admin has `require_account_approval` on
   * (Authentication → Local). With it off the queue is empty and the panel folds
   * itself away rather than occupying the Users screen with a permanent blank.
   */
  export let onDecided: () => void = () => {};

  const dispatch = createEventDispatcher<{ countchange: number }>();

  let accounts: PendingAccount[] = [];
  let loading = false;
  let loaded = false;
  /** UUID currently being decided — disables just that row's two buttons. */
  let deciding: string | null = null;

  onMount(load);

  export async function load() {
    loading = true;
    try {
      accounts = (await UserApprovalsApi.list()).items;
      dispatch('countchange', accounts.length);
    } catch (err: unknown) {
      accounts = [];
      toastStore.error(getErrorMessage(err, $t('settings.approvals.loadFailed')));
    } finally {
      loading = false;
      loaded = true;
    }
  }

  async function decide(account: PendingAccount, action: 'approve' | 'reject') {
    deciding = account.uuid;
    try {
      if (action === 'approve') {
        await UserApprovalsApi.approve(account.uuid);
        toastStore.success($t('settings.approvals.toast.approved', { email: account.email }));
      } else {
        await UserApprovalsApi.reject(account.uuid);
        toastStore.success($t('settings.approvals.toast.rejected', { email: account.email }));
      }
      onDecided();
    } catch (err: unknown) {
      // 409 means somebody else worked the queue first. Reporting it as a
      // generic failure would invite a retry that can only 409 again, so it
      // gets its own message — and the list is reloaded either way so the row
      // that is no longer pending disappears.
      if (isAlreadyDecided(err)) {
        toastStore.error($t('settings.approvals.toast.alreadyDecided', { email: account.email }));
      } else {
        toastStore.error(getErrorMessage(err, $t('settings.approvals.toast.decisionFailed')));
      }
    } finally {
      deciding = null;
      await load();
    }
  }

</script>

{#if !loaded && loading}
  <div class="approvals-loading">{$t('common.loading')}</div>
{:else if accounts.length > 0}
  <section class="approvals">
    <div class="approvals-head">
      <h4>{$t('settings.approvals.title')}</h4>
      <Badge variant="warning">{accounts.length}</Badge>
    </div>
    <p class="approvals-note">{$t('settings.approvals.description')}</p>

    <div class="table-wrap">
      <table class="approvals-table">
        <thead>
          <tr>
            <th>{$t('settings.approvals.account')}</th>
            <th>{$t('settings.approvals.authType')}</th>
            <th>{$t('settings.approvals.requested')}</th>
            <th class="actions-col">{$t('common.actions')}</th>
          </tr>
        </thead>
        <tbody>
          {#each accounts as account (account.uuid)}
            <tr>
              <td>
                <span class="email">{account.email}</span>
                {#if account.full_name}
                  <span class="name">{account.full_name}</span>
                {/if}
                {#if !account.email_verified}
                  <!-- The case an approver most needs flagged: nobody has proved
                       control of this address. -->
                  <span class="flag">
                    <Badge variant="error">{$t('settings.approvals.unverifiedEmail')}</Badge>
                  </span>
                {/if}
              </td>
              <td><Badge variant="default">{account.auth_type}</Badge></td>
              <td class="requested">{formatDateTime(account.created_at, '', $locale)}</td>
              <td class="actions-col">
                <button
                  type="button"
                  class="btn btn-primary btn-row"
                  disabled={deciding === account.uuid}
                  on:click={() => decide(account, 'approve')}
                >
                  {$t('settings.approvals.approve')}
                </button>
                <button
                  type="button"
                  class="btn btn-danger btn-row"
                  disabled={deciding === account.uuid}
                  on:click={() => decide(account, 'reject')}
                >
                  {$t('settings.approvals.reject')}
                </button>
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  </section>
{/if}

<style>
  .approvals-loading {
    padding: var(--space-4) 0;
    color: var(--text-secondary);
    font-size: var(--settings-text-size);
  }

  .approvals {
    margin-bottom: var(--space-6);
    padding: var(--space-4);
    border: 1px solid rgba(var(--warning-color-rgb), 0.4);
    border-radius: var(--radius-lg);
    background: rgba(var(--warning-color-rgb), 0.08);
  }

  .approvals-head {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .approvals-head h4 {
    margin: 0;
    font-size: var(--settings-card-title-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .approvals-note {
    margin: var(--space-1-5) 0 var(--space-3-5);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    line-height: 1.5;
  }

  .table-wrap {
    overflow-x: auto;
  }

  .approvals-table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--settings-help-size);
  }

  .approvals-table th {
    text-align: start;
    padding: var(--space-1-5) var(--space-2-5);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-semibold);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-secondary);
    border-bottom: 1px solid var(--border-color);
    white-space: nowrap;
  }

  .approvals-table td {
    padding: var(--space-2) var(--space-2-5);
    border-bottom: 1px solid var(--border-color);
    color: var(--text-color);
    vertical-align: top;
  }

  .email {
    display: block;
    font-weight: var(--font-weight-medium);
    word-break: break-all;
  }

  .name {
    display: block;
    font-size: var(--settings-badge-size);
    color: var(--text-secondary);
  }

  .flag {
    display: inline-block;
    margin-top: var(--space-1);
  }

  .requested {
    white-space: nowrap;
    color: var(--text-secondary);
  }

  .actions-col {
    text-align: end;
    white-space: nowrap;
  }

  .btn-row {
    padding: var(--space-1) var(--space-3);
    font-size: var(--settings-badge-size);
    margin-inline-start: var(--space-1-5);
  }

  @media (max-width: 768px) {
    .btn-row {
      min-height: 40px;
    }
  }
</style>
