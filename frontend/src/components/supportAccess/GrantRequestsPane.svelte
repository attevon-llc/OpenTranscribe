<script lang="ts">
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    SupportAccessApi,
    type GrantStatus,
    type SupportGrant,
    type TenantPerspective,
  } from '$lib/api/supportAccess';
  import { SUPPORT_STATUS_KEYS } from '$lib/i18n/keyMaps';
  import { supportGrantErrorCode } from '$lib/supportAccess/errors';
  import { SUPPORT_ACCESS_EVENT } from '$lib/supportAccess/events';
  import { grantTargetLabel, userLabel } from '$lib/supportAccess/format';
  import Spinner from '$components/ui/Spinner.svelte';
  import GrantList from './GrantList.svelte';
  import ApproveGrantModal from './ApproveGrantModal.svelte';
  import GrantDecisionNoteModal from './GrantDecisionNoteModal.svelte';
  import GrantUsesModal from './GrantUsesModal.svelte';

  /**
   * One tenant's view of support access: requests waiting for a decision, then history.
   * `perspective` picks the routes (`workspace` = my personal workspace, `org` = my
   * organization as its admin); the grant shape and the rules are identical.
   */
  export let perspective: TenantPerspective;

  const dispatch = createEventDispatcher<{ countchange: number }>();
  const PENDING_LIMIT = 100;
  const PAGE = 25;
  const FILTERS: GrantStatus[] = ['active', 'denied', 'expired', 'revoked', 'lapsed'];

  let pending: SupportGrant[] = [];
  let history: SupportGrant[] = [];
  // The server excludes pending rows from "All" (status=history), so every history page is
  // dense: a page of only pending requests used to render empty beside a Load more button.
  let historyCursor: string | null = null;
  let filter: '' | GrantStatus = '';
  let loading = false;
  let loaded = false;
  let failed = false;
  let busyUuid: string | null = null;

  let approving: SupportGrant | null = null;
  let noting: { grant: SupportGrant; mode: 'deny' | 'revoke' } | null = null;
  let logGrant: SupportGrant | null = null;
  let logOpen = false;

  async function loadPending() {
    const page = await SupportAccessApi.listRequests(perspective, {
      status: 'pending',
      limit: PENDING_LIMIT,
    });
    pending = page.items;
    dispatch('countchange', page.items.length);
  }

  async function loadHistory(append: boolean) {
    const page = await SupportAccessApi.listRequests(perspective, {
      status: filter || 'history',
      limit: PAGE,
      cursor: append ? historyCursor : null,
    });
    history = append ? [...history, ...page.items] : page.items;
    historyCursor = page.next_cursor;
  }

  async function reload(quiet = false) {
    if (!quiet) loading = true;
    try {
      await Promise.all([loadPending(), loadHistory(false)]);
      failed = false;
    } catch (err: unknown) {
      if (!quiet) {
        failed = true;
        toastStore.error(getErrorMessage(err, $t('supportAccess.loadFailed')));
      }
    } finally {
      loading = false;
      loaded = true;
    }
  }

  async function more() {
    loading = true;
    try {
      await loadHistory(true);
    } catch (err: unknown) {
      toastStore.error(getErrorMessage(err, $t('supportAccess.loadFailed')));
    } finally {
      loading = false;
    }
  }

  /** A 409/403 on a decision means someone else decided first or the rule forbids it; never retry. */
  function reportDecisionError(err: unknown, fallbackKey: string) {
    const code = supportGrantErrorCode(err);
    if (code === 'support_grant_already_decided' || code === 'support_grant_lapsed') {
      toastStore.error($t('supportAccess.alreadyDecided'));
    } else if (code === 'support_grant_self_approval') {
      toastStore.error($t('supportAccess.selfApproval'));
    } else {
      toastStore.error(getErrorMessage(err, $t(fallbackKey)));
    }
  }

  async function approve(event: CustomEvent<{ duration_minutes: number }>) {
    const grant = approving;
    if (!grant) return;
    busyUuid = grant.uuid;
    try {
      await SupportAccessApi.approve(perspective, grant.uuid, event.detail);
      toastStore.success($t('supportAccess.approve.approved'));
      approving = null;
    } catch (err: unknown) {
      reportDecisionError(err, 'supportAccess.approve.failed');
      approving = null;
    } finally {
      busyUuid = null;
      await reload(true);
    }
  }

  async function decideWithNote(event: CustomEvent<{ note?: string }>) {
    const target = noting;
    if (!target) return;
    busyUuid = target.grant.uuid;
    try {
      if (target.mode === 'deny') {
        await SupportAccessApi.deny(perspective, target.grant.uuid, event.detail);
        toastStore.success($t('supportAccess.deny.denied'));
      } else {
        await SupportAccessApi.revokeGrant(target.grant.uuid, event.detail);
        toastStore.success($t('supportAccess.revoke.revoked'));
      }
      noting = null;
    } catch (err: unknown) {
      reportDecisionError(
        err,
        target.mode === 'deny' ? 'supportAccess.deny.failed' : 'supportAccess.revoke.failed'
      );
      noting = null;
    } finally {
      busyUuid = null;
      await reload(true);
    }
  }

  const onPush = () => void reload(true);
  onMount(() => {
    void reload();
    window.addEventListener(SUPPORT_ACCESS_EVENT, onPush);
  });
  onDestroy(() => {
    if (typeof window !== 'undefined') window.removeEventListener(SUPPORT_ACCESS_EVENT, onPush);
  });
</script>

{#if loading && !loaded}
  <div class="state"><Spinner /></div>
{:else if failed}
  <p class="state error" role="alert">{$t('supportAccess.loadFailed')}</p>
{:else}
  <section class="block" aria-labelledby="pending-heading-{perspective}">
    <h4 id="pending-heading-{perspective}">
      {$t('supportAccess.section.pending')}
      {#if pending.length > 0}<span class="count">{pending.length}</span>{/if}
    </h4>
    {#if pending.length === 0}
      <p class="state">{$t('supportAccess.empty.pending')}</p>
    {:else}
      <GrantList
        grants={pending}
        perspective="approver"
        caption={$t('supportAccess.section.pending')}
        {busyUuid}
        on:approve={(e) => (approving = e.detail)}
        on:deny={(e) => (noting = { grant: e.detail, mode: 'deny' })}
      />
    {/if}
  </section>

  <section class="block" aria-labelledby="history-heading-{perspective}">
    <div class="history-head">
      <h4 id="history-heading-{perspective}">{$t('supportAccess.section.history')}</h4>
      <label class="filter">
        <span>{$t('supportAccess.filter.status')}</span>
        <select bind:value={filter} on:change={() => reload(true)}>
          <option value="">{$t('supportAccess.filter.all')}</option>
          {#each FILTERS as status (status)}
            <option value={status}>{$t(SUPPORT_STATUS_KEYS[status])}</option>
          {/each}
        </select>
      </label>
    </div>
    {#if history.length > 0}
      <GrantList
        grants={history}
        perspective="approver"
        caption={$t('supportAccess.section.history')}
        {busyUuid}
        on:revoke={(e) => (noting = { grant: e.detail, mode: 'revoke' })}
        on:viewLog={(e) => {
          logGrant = e.detail;
          logOpen = true;
        }}
      />
    {:else if historyCursor === null}
      <p class="state">{$t('supportAccess.empty.history')}</p>
    {/if}
    {#if historyCursor !== null}
      <button type="button" class="btn btn-secondary more" disabled={loading} on:click={more}>
        {$t('supportAccess.loadMore')}
      </button>
    {/if}
  </section>
{/if}

<ApproveGrantModal
  isOpen={approving !== null}
  grant={approving}
  busy={busyUuid !== null}
  onClose={() => (approving = null)}
  on:submit={approve}
/>
<GrantDecisionNoteModal
  isOpen={noting !== null}
  mode={noting?.mode ?? 'deny'}
  name={noting ? userLabel(noting.grant.grantee, $t) || grantTargetLabel(noting.grant, $t) : ''}
  busy={busyUuid !== null}
  onClose={() => (noting = null)}
  on:submit={decideWithNote}
/>
<GrantUsesModal isOpen={logOpen} grant={logGrant} {perspective} onClose={() => (logOpen = false)} />

<style>
  .block {
    margin-bottom: var(--space-6);
  }
  h4 {
    margin: 0 0 var(--space-2) 0;
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }
  .count {
    margin-inline-start: var(--space-1-5);
    padding: 0 var(--space-2);
    border-radius: var(--radius-xl);
    background: var(--warning-bg);
    color: var(--text-color);
    font-size: var(--font-size-xs);
  }
  .history-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
  }
  .filter {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    white-space: nowrap;
  }
  select {
    padding: var(--space-1) var(--space-2);
    font-size: var(--font-size-sm);
  }
  .state {
    margin: var(--space-4) 0;
    text-align: center;
    color: var(--text-secondary);
    font-size: var(--font-size-md);
  }
  .state.error {
    color: var(--error-text);
  }
  .more {
    display: block;
    margin: var(--space-4) auto 0 auto;
  }
</style>
