<!--
  SpaceRunsPanel.svelte — the history of rebuilds, copies and tenant moves, newest first, with Cancel
  while a move builds and Roll back while it is inside its retention window (#978 phase 2).

  Cursor-paged (`next_cursor` is the last run's uuid); while any run is still moving the list
  refreshes itself. The server decides what is allowed (`can_cancel`, `can_rollback`) and says why a
  request is refused; this renders both.
-->
<script lang="ts">
  import './searchSpaces.css';
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { SearchSpacesApi, type SpaceRun } from '$lib/api/searchSpaces';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import {
    isOpenRun,
    moveErrorMessage,
    runKindLabel,
    runStateLabel,
  } from '$lib/settings/searchSpaces';
  import { createPoller } from '$lib/utils/poller';
  import { formatDateTime } from '$lib/utils/formatting';
  import { locale, t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  const dispatch = createEventDispatcher<{ changed: void }>();
  const confirmDialog = createConfirmDialog();
  const { isOpen, title, message, confirmText, variant } = confirmDialog;

  let runs: SpaceRun[] = [];
  let nextCursor: string | null = null;
  let loading = true;
  let loadingMore = false;
  let loadFailed = false;
  let acting: string | null = null;
  const poller = createPoller(() => refresh(), { intervalMs: 10000 });

  $: anyOpen = runs.some(isOpenRun);
  $: if (anyOpen) poller.start();
  $: if (!anyOpen) poller.stop();

  // The newest page again; pages loaded beyond it stay (anything not in it is older).
  export async function refresh() {
    try {
      const page = await SearchSpacesApi.listRuns();
      const newest = new Set(page.runs.map((r) => r.uuid));
      if (runs.length === 0) nextCursor = page.next_cursor ?? null;
      runs = [...page.runs, ...runs.filter((r) => !newest.has(r.uuid))];
      loadFailed = false;
    } catch (error) {
      console.error('Failed to load the search space runs:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  async function loadMore() {
    if (!nextCursor || loadingMore) return;
    loadingMore = true;
    try {
      const page = await SearchSpacesApi.listRuns(nextCursor);
      runs = [...runs, ...page.runs];
      nextCursor = page.next_cursor ?? null;
    } catch (error) {
      console.error('Failed to load more search space runs:', error);
      toastStore.error($t('settings.searchSpaces.runsLoadFailed'));
    } finally {
      loadingMore = false;
    }
  }

  async function act(run: SpaceRun, action: 'cancel' | 'rollback') {
    acting = run.uuid;
    try {
      if (action === 'cancel') await SearchSpacesApi.cancelRun(run.uuid);
      else await SearchSpacesApi.rollbackRun(run.uuid);
      toastStore.success(
        $t(
          action === 'cancel'
            ? 'settings.searchSpaces.cancelled'
            : 'settings.searchSpaces.rollbackQueued'
        )
      );
      await refresh();
      dispatch('changed');
    } catch (error) {
      toastStore.error(moveErrorMessage(error, $t, $t('settings.searchSpaces.actionFailed')));
    } finally {
      acting = null;
    }
  }

  function ask(run: SpaceRun, action: 'cancel' | 'rollback') {
    const cancel = action === 'cancel';
    confirmDialog.request(
      $t(cancel ? 'settings.searchSpaces.cancelTitle' : 'settings.searchSpaces.rollbackTitle'),
      $t(cancel ? 'settings.searchSpaces.cancelMessage' : 'settings.searchSpaces.rollbackMessage'),
      () => act(run, action),
      {
        confirmText: $t(
          cancel ? 'settings.searchSpaces.cancelRun' : 'settings.searchSpaces.rollbackRun'
        ),
        variant: 'danger',
      }
    );
  }

  const modelOf = (space: SpaceRun['source_space']) => space?.model ?? '—';

  onMount(refresh);
  onDestroy(() => poller.stop());
</script>

<section class="ss-panel" data-testid="space-runs-panel" aria-labelledby="space-runs-title">
  <h4 id="space-runs-title" class="ss-panel-title">{$t('settings.searchSpaces.runsTitle')}</h4>
  <p class="ss-panel-help">{$t('settings.searchSpaces.runsHelp')}</p>
  {#if loading}
    <Spinner size="small" />
  {:else if loadFailed && runs.length === 0}
    <p class="ss-error" role="alert">{$t('settings.searchSpaces.runsLoadFailed')}</p>
    <button type="button" class="btn btn-secondary btn-sm" on:click={refresh}>
      {$t('common.retry')}
    </button>
  {:else if runs.length === 0}
    <EmptyState icon="clock" title={$t('settings.searchSpaces.runsEmpty')} />
  {:else}
    <div class="ss-table-scroll">
      <table class="ss-table">
        <thead>
          <tr>
            <th scope="col">{$t('settings.searchSpaces.colKind')}</th>
            <th scope="col">{$t('settings.searchSpaces.colScope')}</th>
            <th scope="col">{$t('settings.searchSpaces.colMove')}</th>
            <th scope="col">{$t('settings.searchSpaces.colStatus')}</th>
            <th scope="col">{$t('settings.searchSpaces.colStarted')}</th>
            <th scope="col">
              <span class="sr-only">{$t('settings.searchSpaces.colActions')}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {#each runs as run (run.uuid)}
            <tr data-testid="space-run-row">
              <th scope="row">{runKindLabel($t, run.kind)}</th>
              <td>
                {run.kind !== 'tenant_move'
                  ? '—'
                  : run.organization_uuid
                    ? $t('settings.searchSpaces.scopeOrganization')
                    : $t('settings.searchSpaces.scopePersonal')}
              </td>
              <td>
                {#if run.kind === 'rebuild' && !run.target_space}
                  —
                {:else}
                  {$t('settings.searchSpaces.fromTo', {
                    from: modelOf(run.source_space),
                    to: modelOf(run.target_space),
                  })}
                {/if}
              </td>
              <td>
                <Badge
                  variant={run.state === 'failed' ? 'error' : isOpenRun(run) ? 'info' : 'default'}
                >
                  {runStateLabel($t, run.state)}
                </Badge>
                {#if run.error}<div class="ss-meta">{run.error}</div>{/if}
                {#if run.retention_ends_at}
                  <div class="ss-meta">
                    {$t('settings.searchSpaces.retentionEnds', {
                      time: formatDateTime(run.retention_ends_at, '', $locale),
                    })}
                  </div>
                {/if}
              </td>
              <td>{formatDateTime(run.created_at, '', $locale)}</td>
              <td>
                <div class="ss-actions">
                  {#if run.can_cancel}
                    <button
                      type="button"
                      class="btn btn-secondary btn-sm"
                      disabled={acting !== null}
                      on:click={() => ask(run, 'cancel')}
                    >
                      {$t('settings.searchSpaces.cancelRun')}
                    </button>
                  {/if}
                  {#if run.can_rollback}
                    <button
                      type="button"
                      class="btn btn-secondary btn-sm"
                      disabled={acting !== null}
                      on:click={() => ask(run, 'rollback')}
                    >
                      {$t('settings.searchSpaces.rollbackRun')}
                    </button>
                  {/if}
                </div>
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    {#if nextCursor}
      <button
        type="button"
        class="btn btn-secondary btn-sm"
        disabled={loadingMore}
        on:click={loadMore}
      >
        {#if loadingMore}<Spinner size="small" />{/if}
        {$t('common.loadMore')}
      </button>
    {/if}
  {/if}
</section>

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
