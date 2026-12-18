<script lang="ts">
  import { formatDateTime } from '$lib/utils/formatting';
  /**
   * The signed-in user's own takedowns (issue #1254). A taken-down file 404s for its owner
   * everywhere, and the live in-app notice only reaches a session that happened to be open,
   * so this list is the owner's durable way to learn why a file vanished and how to dispute it.
   * It shows what the owner was told, never the operator's internal basis or the requester.
   */
  import { onMount } from 'svelte';
  import { t, locale } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import { getErrorMessage } from '$lib/utils/apiError';
  import Spinner from '$components/ui/Spinner.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import CursorPager from '$components/ui/CursorPager.svelte';
  import {
    currentCursor,
    firstPage,
    hasPrevious,
    nextPage,
    pageNumber,
    previousPage,
    type CursorPages,
  } from '$lib/paging/cursorPages';
  import { TakedownNoticesApi, type OwnerTakedown } from '$lib/api/takedownNotices';
  import TakedownStatusChip from '$components/takedown/TakedownStatusChip.svelte';
  import { TAKEDOWN_NOTICE_TYPE_KEYS, labelFor } from '$lib/i18n/keyMaps';

  const PAGE_SIZE = 50;

  let items: OwnerTakedown[] = [];
  let loading = true;
  let loadFailed = false;
  let pages: CursorPages = firstPage();
  let nextCursor: string | null = null;

  async function load(target: CursorPages) {
    loading = true;
    try {
      const page = await TakedownNoticesApi.listMine({
        limit: PAGE_SIZE,
        cursor: currentCursor(target),
      });
      items = page.takedowns;
      nextCursor = page.next_cursor;
      pages = target;
    } catch (err) {
      loadFailed = true;
      toastStore.error(getErrorMessage(err, $t('takedown.mine.loadFailed')));
    } finally {
      loading = false;
    }
  }

  onMount(() => load(pages));

  function dispute(item: OwnerTakedown): string {
    if (item.dispute_to === 'organization') {
      return $t('takedown.mine.disputeOrganization', { id: item.file_uuid });
    }
    return item.abuse_contact_email
      ? $t('takedown.mine.disputeOperator', { email: item.abuse_contact_email, id: item.file_uuid })
      : $t('takedown.mine.disputeOperatorNoEmail', { id: item.file_uuid });
  }
</script>

<div class="mine">
  <h3 class="section-title">{$t('takedown.mine.title')}</h3>
  <p class="section-description">{$t('takedown.mine.description')}</p>

  {#if loading}
    <div class="settings-state-row">
      <Spinner size="small" /><span>{$t('common.loading')}</span>
    </div>
  {:else if loadFailed}
    <div class="settings-state-row error">{$t('takedown.mine.loadFailed')}</div>
  {:else if items.length === 0}
    <EmptyState
      title={$t('takedown.mine.emptyTitle')}
      description={$t('takedown.mine.emptyMessage')}
    />
  {:else}
    <ul class="cards">
      {#each items as item (item.link_uuid)}
        <li class="card">
          <div class="card-head">
            <strong>
              {item.file_title ?? $t('takedown.mine.fileRemoved')}
            </strong>
            <TakedownStatusChip status={item.status} />
          </div>
          <dl>
            <dt>{$t('takedown.mine.type')}</dt>
            <dd>{labelFor($t, TAKEDOWN_NOTICE_TYPE_KEYS, item.notice_type)}</dd>
            <dt>{$t('takedown.mine.takenDownOn')}</dt>
            <dd>{formatDateTime(item.quarantined_at, '', $locale)}</dd>
            {#if item.outcome_at}
              <dt>{$t('takedown.mine.outcomeOn')}</dt>
              <dd>{formatDateTime(item.outcome_at, '', $locale)}</dd>
            {/if}
            <dt>{$t('takedown.mine.reason')}</dt>
            <dd class="reason">{item.owner_reason}</dd>
          </dl>
          {#if item.status !== 'released'}
            <p class="dispute">{dispute(item)}</p>
          {/if}
        </li>
      {/each}
    </ul>
    <CursorPager
      page={pageNumber(pages)}
      hasPrevious={hasPrevious(pages)}
      hasNext={nextCursor !== null}
      {loading}
      onprevious={() => load(previousPage(pages))}
      onnext={() => nextCursor && load(nextPage(pages, nextCursor))}
    />
  {/if}
</div>

<style>
  .mine {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .settings-state-row.error {
    color: var(--color-error-text);
  }

  .cards {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .card {
    padding: var(--space-3-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--bg-color);
  }

  .card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    margin-bottom: var(--space-2);
  }

  dl {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: var(--space-1) var(--space-4);
    margin: 0;
    font-size: var(--font-size-sm);
  }

  dt {
    color: var(--text-secondary);
  }

  dd {
    margin: 0;
  }

  .reason {
    overflow-wrap: anywhere;
  }

  .dispute {
    margin: var(--space-3) 0 0;
    font-size: var(--font-size-sm);
    overflow-wrap: anywhere;
  }
</style>
