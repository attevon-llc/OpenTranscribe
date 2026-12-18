<!--
  RequestsTab.svelte — the data subject request log (super_admin; an organization administrator
  gets the organization's own through `scope="org"`).

  A cursor-paged list from the server, with its filters as query parameters (status, kind,
  overdue). The server computes `overdue` and the effective deadline; this only shows them. A
  request recorded outside the app is added with the Record dialog; a row opens its detail with the
  moves the server allows.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import RequestDialog from './RequestDialog.svelte';
  import RequestDetail from './RequestDetail.svelte';
  import {
    PrivacyRightsApi,
    type DsrKind,
    type DsrOut,
    type DsrStatus,
    type RightsScope,
  } from '$lib/api/privacyRights';
  import {
    DSR_KINDS,
    KIND_KEY,
    STATUS_KEY,
    STATUS_VARIANT,
  } from '$lib/settings/privacyRequestView';
  import { formatDateTime } from '$lib/utils/formatting';
  import { locale, t } from '$stores/app/locale';

  export let scope: RightsScope = 'admin';

  let items: DsrOut[] = [];
  let nextCursor: string | null = null;
  let status: '' | DsrStatus = '';
  let kind: '' | DsrKind = '';
  let overdueOnly = false;
  let loading = true;
  let loadingMore = false;
  let loadFailed = false;
  let openUuid: string | null = null;
  let recording = false;

  const query = (cursor?: string) => ({
    status: status || undefined,
    kind: kind || undefined,
    overdue: overdueOnly || undefined,
    cursor,
    limit: 50,
  });

  async function load() {
    loading = true;
    loadFailed = false;
    openUuid = null;
    try {
      const page = await PrivacyRightsApi.listRequests(scope, query());
      items = page.items;
      nextCursor = page.next_cursor ?? null;
    } catch (error) {
      console.error('Failed to load the data subject requests:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  async function more() {
    if (!nextCursor || loadingMore) return;
    loadingMore = true;
    try {
      const page = await PrivacyRightsApi.listRequests(scope, query(nextCursor));
      items = [...items, ...page.items];
      nextCursor = page.next_cursor ?? null;
    } catch (error) {
      console.error('Failed to load more requests:', error);
      loadFailed = true;
    } finally {
      loadingMore = false;
    }
  }

  const replace = (next: DsrOut) => (items = items.map((i) => (i.uuid === next.uuid ? next : i)));

  function recorded(request: DsrOut) {
    recording = false;
    items = [request, ...items];
  }

  onMount(() => {
    void load();
  });
</script>

<SettingsCard
  title={$t('privacyData.requests.title')}
  description={$t('privacyData.requests.intro')}
>
  <div class="bar">
    <label>
      <span>{$t('privacyData.requests.filterStatus')}</span>
      <select bind:value={status} on:change={load}>
        <option value="">{$t('privacyData.requests.filterAll')}</option>
        {#each Object.keys(STATUS_KEY) as s (s)}
          <option value={s}>{$t(STATUS_KEY[s as DsrStatus])}</option>
        {/each}
      </select>
    </label>
    <label>
      <span>{$t('privacyData.requests.filterKind')}</span>
      <select bind:value={kind} on:change={load}>
        <option value="">{$t('privacyData.requests.filterAll')}</option>
        {#each DSR_KINDS as k (k.kind)}
          <option value={k.kind}>{$t(k.label)}</option>
        {/each}
      </select>
    </label>
    <label class="check">
      <input type="checkbox" bind:checked={overdueOnly} on:change={load} />
      <span>{$t('privacyData.requests.overdueOnly')}</span>
    </label>
    <button class="btn btn-primary" type="button" on:click={() => (recording = true)}>
      {$t('privacyData.requests.recordButton')}
    </button>
  </div>

  {#if loading}
    <SettingsSkeleton variant="rows" count={4} label={$t('common.loading')} />
  {:else if loadFailed && items.length === 0}
    <p class="error" role="alert">{$t('privacyData.requests.loadError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else if items.length === 0}
    <EmptyState icon="info" title={$t('privacyData.requests.empty')} description="" />
  {:else}
    <ul class="list" data-testid="request-list">
      {#each items as item (item.uuid)}
        <li>
          <button
            class="row"
            type="button"
            data-testid="request-row"
            aria-expanded={openUuid === item.uuid}
            on:click={() => (openUuid = openUuid === item.uuid ? null : item.uuid)}
          >
            <strong>{$t(KIND_KEY[item.kind])}</strong>
            <Badge variant={STATUS_VARIANT[item.status]}>{$t(STATUS_KEY[item.status])}</Badge>
            {#if item.overdue}
              <Badge variant="error">{$t('privacyData.requests.overdue')}</Badge>
            {/if}
            <span class="meta" dir="auto">
              {item.subject_reference ?? item.subject_user_uuid ?? ''}
            </span>
            <span class="meta">{formatDateTime(item.effective_due_at, '-', $locale)}</span>
          </button>
          {#if openUuid === item.uuid}
            <RequestDetail request={item} {scope} on:changed={(e) => replace(e.detail)} />
          {/if}
        </li>
      {/each}
    </ul>
    {#if nextCursor}
      <button class="btn btn-secondary" type="button" disabled={loadingMore} on:click={more}>
        {$t('privacyData.loadMore')}
      </button>
    {/if}
  {/if}
</SettingsCard>

<RequestDialog
  isOpen={recording}
  {scope}
  onClose={() => (recording = false)}
  onRecorded={recorded}
/>

<style>
  .bar {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
    align-items: flex-end;
    margin-block-end: var(--space-3);
  }

  label {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--settings-label-size);
  }

  label.check {
    flex-direction: row;
    align-items: center;
    gap: var(--space-2);
  }

  .list {
    list-style: none;
    margin: 0 0 var(--space-3);
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: center;
    inline-size: 100%;
    padding: var(--space-2) var(--space-3);
    text-align: start;
    color: var(--text-color);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    cursor: pointer;
  }

  .meta {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .error {
    color: var(--error-text);
  }
</style>
