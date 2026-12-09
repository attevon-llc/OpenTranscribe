<!--
  ConsentTab.svelte — who has consented to voice identification, profile by profile.

  A cursor-paged list from the server (`scope` picks the whole deployment for a super administrator
  or the organization for an organization administrator). "Notice outdated" means the consent was
  given against text that has since changed. A row opens its record history (newest first); the
  history is evidence kept by the server, never edited here.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import {
    PrivacyApi,
    type ConsentRecord,
    type ConsentState,
    type ProfileConsentRow,
  } from '$lib/api/privacy';
  import type { RightsScope } from '$lib/api/privacyRights';
  import { formatDateTime } from '$lib/utils/formatting';
  import { locale, t } from '$stores/locale';

  export let scope: RightsScope = 'admin';

  const STATE_KEY: Record<ConsentState, string> = {
    unspecified: 'privacyData.consent.state.unspecified',
    granted: 'privacyData.consent.state.granted',
    withdrawn: 'privacyData.consent.state.withdrawn',
  };
  const ACTION_KEY: Record<ConsentRecord['action'], string> = {
    grant: 'privacyData.consent.action.grant',
    decline: 'privacyData.consent.action.decline',
    withdraw: 'privacyData.consent.action.withdraw',
  };

  let rows: ProfileConsentRow[] = [];
  let nextCursor: string | null = null;
  let filter: '' | ConsentState = '';
  let loading = true;
  let loadingMore = false;
  let loadFailed = false;
  let open: string | null = null;
  let history: ConsentRecord[] = [];
  let historyFailed = false;

  async function fetchPage(cursor?: string) {
    const query = { state: filter || undefined, cursor, limit: 50 };
    return scope === 'admin'
      ? PrivacyApi.listConsentAdmin(query)
      : PrivacyApi.listConsentOrg(query);
  }

  async function load() {
    loading = true;
    loadFailed = false;
    open = null;
    try {
      const page = await fetchPage();
      rows = page.items;
      nextCursor = page.next_cursor ?? null;
    } catch (error) {
      console.error('Failed to load the consent overview:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  async function more() {
    if (!nextCursor || loadingMore) return;
    loadingMore = true;
    try {
      const page = await fetchPage(nextCursor);
      rows = [...rows, ...page.items];
      nextCursor = page.next_cursor ?? null;
    } catch (error) {
      console.error('Failed to load more of the consent overview:', error);
      loadFailed = true;
    } finally {
      loadingMore = false;
    }
  }

  async function toggleHistory(row: ProfileConsentRow) {
    if (open === row.profile_uuid) {
      open = null;
      return;
    }
    open = row.profile_uuid;
    history = [];
    historyFailed = false;
    try {
      history = (await PrivacyApi.getProfileConsent(row.profile_uuid)).records;
    } catch (error) {
      console.error('Failed to load the consent history:', error);
      historyFailed = true;
    }
  }

  onMount(() => {
    void load();
  });
</script>

<SettingsCard title={$t('privacyData.consent.title')} description={$t('privacyData.consent.intro')}>
  <div class="filter">
    <label for="consent-filter-{scope}">{$t('privacyData.consent.filter')}</label>
    <select id="consent-filter-{scope}" bind:value={filter} on:change={load}>
      <option value="">{$t('privacyData.consent.filterAll')}</option>
      <option value="unspecified">{$t(STATE_KEY.unspecified)}</option>
      <option value="granted">{$t(STATE_KEY.granted)}</option>
      <option value="withdrawn">{$t(STATE_KEY.withdrawn)}</option>
    </select>
  </div>

  {#if loading}
    <SettingsSkeleton variant="rows" count={4} label={$t('common.loading')} />
  {:else if loadFailed && rows.length === 0}
    <p class="error" role="alert">{$t('privacyData.consent.loadError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else if rows.length === 0}
    <EmptyState icon="info" title={$t('privacyData.consent.empty')} description="" />
  {:else}
    <table class="settings-table" data-testid="consent-table">
      <thead>
        <tr>
          <th scope="col">{$t('privacyData.consent.colProfile')}</th>
          <th scope="col">{$t('privacyData.consent.colState')}</th>
          <th scope="col">{$t('privacyData.consent.colNotice')}</th>
          <th scope="col">{$t('privacyData.consent.colRecorded')}</th>
          <th scope="col"><span class="sr-only">{$t('privacyData.consent.colActions')}</span></th>
        </tr>
      </thead>
      <tbody>
        {#each rows as row (row.profile_uuid)}
          <tr data-testid="consent-row">
            <td dir="auto">{row.name}</td>
            <td>
              <Badge variant={row.state === 'granted' ? 'success' : row.state === 'withdrawn' ? 'warning' : 'default'}>
                {$t(STATE_KEY[row.state])}
              </Badge>
              {#if row.restricted}
                <Badge variant="info">{$t('privacyData.consent.restricted')}</Badge>
              {/if}
            </td>
            <td>
              {#if row.notice_key}
                <span dir="ltr">{row.notice_key} v{row.notice_version}</span>
                {#if row.notice_outdated}
                  <Badge variant="warning">{$t('privacyData.consent.outdated')}</Badge>
                {/if}
              {:else}
                -
              {/if}
            </td>
            <td>{formatDateTime(row.recorded_at, '-', $locale)}</td>
            <td>
              <button
                class="btn btn-secondary btn-sm"
                type="button"
                aria-expanded={open === row.profile_uuid}
                on:click={() => toggleHistory(row)}
              >
                {$t('privacyData.consent.history')}
              </button>
            </td>
          </tr>
          {#if open === row.profile_uuid}
            <tr>
              <td colspan="5">
                {#if historyFailed}
                  <p class="error" role="alert">{$t('privacyData.consent.historyError')}</p>
                {:else if history.length === 0}
                  <p class="meta">{$t('privacyData.consent.historyEmpty')}</p>
                {:else}
                  <ul class="history" data-testid="consent-history">
                    {#each history as record (record.uuid)}
                      <li>
                        <strong>{$t(ACTION_KEY[record.action])}</strong>
                        <span class="meta">
                          {formatDateTime(record.recorded_at, '-', $locale)} · {record.purpose} · {record.lawful_basis}
                          {#if record.notice_key}· {record.notice_key} v{record.notice_version}{/if}
                        </span>
                      </li>
                    {/each}
                  </ul>
                {/if}
              </td>
            </tr>
          {/if}
        {/each}
      </tbody>
    </table>
    {#if nextCursor}
      <button class="btn btn-secondary" type="button" disabled={loadingMore} on:click={more}>
        {$t('privacyData.loadMore')}
      </button>
    {/if}
  {/if}
</SettingsCard>

<style>
  .filter {
    display: flex;
    gap: var(--space-2);
    align-items: center;
    margin-block-end: var(--space-3);
    font-size: var(--settings-label-size);
  }

  .history {
    margin: 0;
    padding-inline-start: var(--space-5);
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .meta {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .error {
    margin: 0;
    color: var(--error-text);
  }

  .sr-only {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    overflow: hidden;
    clip-path: inset(50%);
  }
</style>
