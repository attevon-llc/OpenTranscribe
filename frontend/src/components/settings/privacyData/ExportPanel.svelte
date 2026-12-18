<!--
  ExportPanel.svelte — the caller's own exports: request one, watch it build, download it.

  The archive is built by the server (JSON of the person's own data; the raw voiceprint vector is
  never in it). While one is `pending` or `running` the list is re-read every few seconds; a
  `ready` export has a download button that asks the server for a short-lived link. The server may
  refuse a request (409 `export_disabled`) and says why; this shows it.
-->
<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import {
    PrivacyRightsApi,
    isExportActive,
    type ExportOut,
    type ExportStatus,
  } from '$lib/api/privacyRights';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { formatDateTime, formatFileSize } from '$lib/utils/formatting';
  import { locale, t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  export let pollMs = 3000;

  const STATUS_KEY: Record<ExportStatus, string> = {
    pending: 'privacyData.export.status.pending',
    running: 'privacyData.export.status.running',
    ready: 'privacyData.export.status.ready',
    failed: 'privacyData.export.status.failed',
    expired: 'privacyData.export.status.expired',
  };
  const VARIANT: Record<ExportStatus, 'info' | 'success' | 'error' | 'default'> = {
    pending: 'info',
    running: 'info',
    ready: 'success',
    failed: 'error',
    expired: 'default',
  };

  let items: ExportOut[] = [];
  let loading = true;
  let loadFailed = false;
  let busy = false;
  let errorKey = '';
  let timer: ReturnType<typeof setTimeout> | null = null;
  let alive = true;

  async function load() {
    try {
      items = (await PrivacyRightsApi.listMyExports()).items;
      loadFailed = false;
    } catch (error) {
      console.error('Failed to load my exports:', error);
      loadFailed = true;
    } finally {
      loading = false;
      schedule();
    }
  }

  function schedule() {
    if (timer) clearTimeout(timer);
    timer = null;
    if (alive && items.some((i) => isExportActive(i.status))) {
      timer = setTimeout(() => void load(), pollMs);
    }
  }

  async function request() {
    if (busy) return;
    busy = true;
    errorKey = '';
    try {
      const created = await PrivacyRightsApi.createMyExport('account');
      items = [created, ...items.filter((i) => i.uuid !== created.uuid)];
      schedule();
    } catch (error) {
      console.error('Failed to request an export:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.export.requestError');
    } finally {
      busy = false;
    }
  }

  async function download(item: ExportOut) {
    try {
      const link = await PrivacyRightsApi.downloadMyExport(item.uuid);
      window.location.assign(link.url);
    } catch (error) {
      console.error('Failed to get the export download link:', error);
      toastStore.error($t(privacyDataErrorKey(error, 'privacyData.export.downloadError')));
      await load();
    }
  }

  onMount(() => {
    void load();
  });
  onDestroy(() => {
    alive = false;
    if (timer) clearTimeout(timer);
  });
</script>

<SettingsCard title={$t('privacyData.export.title')} description={$t('privacyData.export.intro')}>
  <button
    class="btn btn-primary"
    type="button"
    disabled={busy}
    data-testid="export-request"
    on:click={request}
  >
    {$t('privacyData.export.request')}
  </button>
  {#if errorKey}
    <p class="error" role="alert" data-testid="export-error">{$t(errorKey)}</p>
  {/if}

  {#if loading}
    <SettingsSkeleton variant="rows" count={2} label={$t('common.loading')} />
  {:else if loadFailed && items.length === 0}
    <p class="error" role="alert">{$t('privacyData.export.loadError')}</p>
  {:else if items.length === 0}
    <p class="meta">{$t('privacyData.export.empty')}</p>
  {:else}
    <ul class="list" data-testid="export-list">
      {#each items as item (item.uuid)}
        <li data-testid="export-{item.status}">
          <Badge variant={VARIANT[item.status]}>{$t(STATUS_KEY[item.status])}</Badge>
          <span class="meta">
            {item.scope === 'profile'
              ? $t('privacyData.export.scopeProfile')
              : $t('privacyData.export.scopeAccount')}
            · {formatDateTime(item.created_at, '-', $locale)}
            {#if item.size_bytes}· {formatFileSize(item.size_bytes)}{/if}
          </span>
          {#if item.status === 'ready'}
            <button class="btn btn-secondary btn-sm" type="button" on:click={() => download(item)}>
              {$t('privacyData.export.download')}
            </button>
            {#if item.expires_at}
              <span class="meta">
                {$t('privacyData.export.expires', {
                  when: formatDateTime(item.expires_at, '-', $locale),
                })}
              </span>
            {/if}
          {:else if item.status === 'failed'}
            <span class="meta">{$t('privacyData.export.failedHint')}</span>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
</SettingsCard>

<style>
  .list {
    list-style: none;
    margin: var(--space-3) 0 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  li {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: center;
  }

  .meta {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .error {
    margin: var(--space-2) 0 0;
    color: var(--error-text);
  }
</style>
