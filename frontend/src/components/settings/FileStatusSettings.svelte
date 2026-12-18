<script lang="ts">
  import { resolve } from '$app/paths';
  /**
   * Condensed File Status, the Settings face of `/file-status`.
   *
   * Counts, the files that need attention and the last day's uploads, from the same
   * `GET /my-files/status` the full page reads (same cache key, so opening either warms the
   * other). The per-task grid, filters and detail modal stay on the full page behind
   * "Open full screen": one canonical view, no second copy of it.
   */
  import { onMount, onDestroy } from 'svelte';
  import { apiCache, cacheKey, CacheTTL } from '$lib/api/apiCache';
  import {
    fetchFileStatusSummary,
    loadSectionData,
    peekSectionData,
    SectionDataKey,
  } from '$lib/settings/sectionData';
  import { settingsReturnQuery, stampSettingsReturn } from '$lib/settings/returnToSettings';
  import { getErrorMessage } from '$lib/utils/apiError';
  import { createPoller } from '$lib/utils/poller';
  import { t, locale } from '$stores/app/locale';
  import { formatFileAge } from '$lib/utils/formatting';
  import { translateFileStatus } from '$lib/fileStatus/statusLabel';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import StatusBadge from '$components/ui/Badge.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import Banner from '$components/ui/Banner.svelte';

  interface StatusFile {
    uuid: string;
    filename: string;
    status: string | null;
    display_status: string;
    formatted_file_age: string;
    upload_time?: string | null;
  }
  interface StatusPayload {
    status_counts: Record<'total' | 'completed' | 'processing' | 'pending' | 'error', number>;
    problem_files: { count: number; files: StatusFile[] };
    recent_files: { count: number; files: StatusFile[] };
    has_problems: boolean;
  }

  const POLL_MS = 30_000;
  const COUNTS = [
    { key: 'total', label: 'fileStatus.totalFiles' },
    { key: 'completed', label: 'common.completed' },
    { key: 'processing', label: 'common.processing' },
    { key: 'pending', label: 'common.pending' },
    { key: 'error', label: 'fileStatus.errors' },
  ] as const;

  // Shown at once when the section was seen recently, then refreshed behind it (skeleton on a cold miss only).
  let data: StatusPayload | null =
    peekSectionData<StatusPayload>(SectionDataKey.fileStatus) ?? null;
  let loading = data === null;
  let error: string | null = null;

  function variantFor(status: string | null): 'success' | 'warning' | 'error' | 'info' | 'default' {
    switch (status) {
      case 'completed':
        return 'success';
      case 'error':
        return 'error';
      case 'processing':
        return 'info';
      case 'pending':
        return 'warning';
      default:
        return 'default';
    }
  }

  async function load(silent = false) {
    if (!silent) loading = true;
    try {
      if (silent) apiCache.invalidate('status:');
      data = await loadSectionData<StatusPayload>(SectionDataKey.fileStatus, () =>
        apiCache.getOrFetch(
          cacheKey.status(),
          () => fetchFileStatusSummary<StatusPayload>(),
          CacheTTL.STATUS
        )
      );
      error = null;
    } catch (err: unknown) {
      // A failed refresh keeps what is on screen; only a cold failure shows the error.
      if (!silent && !data) error = getErrorMessage(err, $t('fileStatus.loadFailed'));
    } finally {
      loading = false;
    }
  }

  const poller = createPoller(() => load(true), { intervalMs: POLL_MS });

  const onInvalidated = (event: Event) => {
    const scope = (event as CustomEvent).detail?.scope;
    if (scope === 'files' || scope === 'all') void load(true);
  };

  onMount(() => {
    void load();
    poller.start();
    window.addEventListener('cache-invalidated', onInvalidated);
  });

  onDestroy(() => {
    poller.stop();
    if (typeof window !== 'undefined')
      window.removeEventListener('cache-invalidated', onInvalidated);
  });
</script>

{#snippet fileRow(f: StatusFile)}
  <li>
    <a class="file-name" href={resolve('/files/[id]', { id: f.uuid })}>{f.filename}</a>
    <span class="file-age">{formatFileAge(f.upload_time, $locale) || f.formatted_file_age}</span>
    <StatusBadge variant={variantFor(f.status)}>
      {translateFileStatus($t, f.status, f.display_status)}
    </StatusBadge>
  </li>
{/snippet}

<div class="content-section">
  <div class="section-header-row">
    <div>
      <p class="section-description">{$t('settings.fileStatus.description')}</p>
    </div>
    <a
      href={resolve(`/file-status?${settingsReturnQuery('file-status')}`)}
      class="btn btn-secondary open-full"
      data-testid="file-status-open-full"
      on:click={() => stampSettingsReturn('file-status')}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <polyline points="15 3 21 3 21 9"></polyline>
        <polyline points="9 21 3 21 3 15"></polyline>
        <line x1="21" y1="3" x2="14" y2="10"></line>
        <line x1="3" y1="21" x2="10" y2="14"></line>
      </svg>
      {$t('settings.fileStatus.openFullScreen')}
    </a>
  </div>

  {#if loading && !data}
    <div class="loading-state"><Spinner label={$t('common.loading')} size="large" /></div>
  {:else if error}
    <Banner tone="error">{error}</Banner>
  {:else if data}
    <div class="counts">
      {#each COUNTS as c (c.key)}
        <div class="count-card" class:error={c.key === 'error' && data.status_counts.error > 0}>
          <div class="count-number">{data.status_counts[c.key]}</div>
          <div class="count-label">{$t(c.label)}</div>
        </div>
      {/each}
    </div>

    {#if data.has_problems}
      <h4 class="list-title">{$t('fileStatus.filesNeedAttention')}</h4>
      <ul class="file-list">
        {#each data.problem_files.files as f (f.uuid)}
          {@render fileRow(f)}
        {/each}
      </ul>
    {:else}
      <p class="all-normal">
        <MenuIcon name="status-success" size="md" />{$t('fileStatus.allFilesNormal')}
      </p>
    {/if}

    <h4 class="list-title">{$t('fileStatus.recentFiles')}</h4>
    {#if data.recent_files.files.length}
      <ul class="file-list">
        {#each data.recent_files.files as f (f.uuid)}
          {@render fileRow(f)}
        {/each}
      </ul>
    {:else}
      <p class="empty">{$t('settings.fileStatus.noRecent')}</p>
    {/if}
  {/if}
</div>

<style>
  .section-header-row {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: var(--space-4);
    margin-bottom: var(--space-4);
    padding-inline-end: var(--space-8);
  }

  .section-header-row .section-description {
    margin-bottom: 0;
  }

  .open-full {
    text-decoration: none;
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    white-space: nowrap;
  }

  .loading-state {
    display: flex;
    justify-content: center;
    padding: var(--space-8) 0;
  }

  .counts {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
    gap: var(--space-3);
    margin-bottom: var(--space-6);
  }

  .count-card {
    padding: var(--space-3) var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background-color: var(--background-color);
  }

  .count-number {
    font-size: var(--settings-section-title-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .count-label {
    font-size: var(--settings-badge-size);
    color: var(--text-secondary);
  }

  .count-card.error .count-number {
    color: var(--error-text);
  }

  .list-title {
    margin: 0 0 var(--space-2);
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-secondary);
  }

  .file-list {
    margin: 0 0 var(--space-6);
    padding: 0;
    list-style: none;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    overflow: hidden;
  }

  .file-list li {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-2) var(--space-3);
    background-color: var(--background-color);
  }

  .file-list li + li {
    border-top: 1px solid var(--border-color);
  }

  .file-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--text-color);
    text-decoration: none;
  }

  .file-name:hover {
    color: var(--primary-on-surface);
    text-decoration: underline;
  }

  .file-age {
    font-size: var(--settings-badge-size);
    color: var(--text-secondary);
    white-space: nowrap;
  }

  .all-normal {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .all-normal :global(.menu-icon) {
    color: var(--success-text);
  }

  .all-normal,
  .empty {
    margin: 0 0 var(--space-6);
    font-size: var(--settings-text-size);
    color: var(--text-secondary);
  }
</style>
