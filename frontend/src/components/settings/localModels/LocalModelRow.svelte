<!--
  LocalModelRow.svelte - one catalog model in the library (issue #1246): what it is, what state it
  is in, and the buttons that apply. Presentational: the library owns every request.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import ProgressBar from '$components/ui/ProgressBar.svelte';
  import LicenceAcceptDialog from './LicenceAcceptDialog.svelte';
  import PrecisionChoice from './PrecisionChoice.svelte';
  import RestrictedDownloadDialog from './RestrictedDownloadDialog.svelte';
  import { t } from '$stores/locale';
  import {
    FAMILY_KEYS,
    formatModelBytes,
    LANGUAGE_KEYS,
    recommendedKey,
    rowView,
    STATUS_KEYS,
    type RowStatus,
  } from '$lib/settings/localModelView';
  import type { LocalModelEntry, PrecisionName } from '$lib/api/localModels';

  export let entry: LocalModelEntry;
  /** The model whose install runs now (one at a time), or null. */
  export let installing: string | null = null;
  /** The engine answered the catalog read; Install is disabled when it did not. */
  export let engineReachable = true;
  export let locale = 'en';
  /** An activation is under way: switching is refused until it ends. */
  export let switching = false;
  /** Translated sentence for an error that belongs to this row (e.g. a refused start). */
  export let errorText = '';

  const dispatch = createEventDispatcher<{
    install: string;
    installAndUse: string;
    cancel: string;
    activate: string;
    uninstall: string;
    licenceAccepted: void;
    precision: { modelId: string; precision: PrecisionName };
  }>();

  let reviewing = false;
  let acknowledging = false;
  /** The install the acknowledgement is for also makes the model the active one. */
  let andUse = false;

  function startInstall(use = false) {
    andUse = use;
    if (view.acknowledgeBeforeInstall) acknowledging = true;
    else dispatch(use ? 'installAndUse' : 'install', entry.id);
  }

  function useModel() {
    if (view.activateInstalls) startInstall(true);
    else dispatch('activate', entry.id);
  }

  $: view = rowView(entry, installing, { engineReachable });
  $: job = entry.install ?? null;
  $: variant = (
    {
      active: 'success',
      installed: 'info',
      installedNotServed: 'warning',
      notInstalled: 'default',
      pulling: 'info',
      converting: 'info',
      exporting: 'info',
      verifying: 'info',
    } as Record<RowStatus, 'success' | 'info' | 'warning' | 'default'>
  )[view.status];
  // A download and an export (conversion) say how far they are; the other phases say which.
  function progressText(percent: number): string {
    return view.status === 'exporting'
      ? $t('settings.localModels.status.convertingPercent', { percent })
      : $t('settings.localModels.status.downloadingPercent', { percent });
  }
  $: measured = (view.status === 'pulling' || view.status === 'exporting') && view.percent !== null;
  $: statusText =
    measured && view.percent !== null
      ? progressText(Math.round(view.percent))
      : $t(STATUS_KEYS[view.status]);
  // Screen readers hear progress in 10% steps, not every tick.
  $: announced =
    measured && view.percent !== null
      ? progressText(Math.floor(view.percent / 10) * 10)
      : statusText;
  $: shownError = errorText || (view.errorKey ? $t(view.errorKey) : '');
</script>

<li class="model-row" class:active={view.status === 'active'} data-testid="local-model-{entry.id}">
  <div class="row-main">
    <div class="identity">
      <span class="model-name">{entry.display_name}</span>
      <Badge {variant}>{statusText}</Badge>
      <Badge variant={entry.commercial_use ? 'default' : 'warning'} title={entry.licence_id}>
        {entry.commercial_use
          ? entry.licence_id
          : `${entry.licence_id} - ${$t('settings.localModels.licence.nonCommercial')}`}
      </Badge>
      {#each entry.recommended_for as task (task)}
        {@const key = recommendedKey(task)}
        {#if key}
          <span data-testid="recommended-{task}">
            <Badge variant="info">{$t(key)}</Badge>
          </span>
        {/if}
      {/each}
      {#if view.showReviewLicence}
        <Badge variant="warning">{$t('settings.localModels.licence.required')}</Badge>
      {/if}
      <span class="sr-only" role="status" aria-live="polite">{announced}</span>
    </div>
    <div class="facts">
      <span>
        {$t('settings.localModels.size', { size: formatModelBytes(entry.approx_bytes, locale) })}
      </span>
      <span>{$t('settings.localModels.vram', { gb: entry.vram_hint_gb })}</span>
      <span>{$t(FAMILY_KEYS[entry.family])}</span>
      <span>{$t(LANGUAGE_KEYS[entry.language_support])}</span>
      <span>{$t('settings.localModels.languageCount', { languages: entry.language_count })}</span>
      <span>{$t('settings.localModels.timestampGrid', { ms: entry.timestamp_grid_ms })}</span>
      <span>
        {entry.supports_translation
          ? $t('settings.localModels.translates')
          : $t('settings.localModels.noTranslation')}
      </span>
    </div>
    <PrecisionChoice
      {entry}
      {locale}
      disabled={view.inFlight || installing !== null || switching}
      on:choose={(e) => dispatch('precision', { modelId: entry.id, precision: e.detail })}
    />
  </div>

  <div class="actions">
    {#if view.showCancel}
      <button
        type="button"
        class="btn btn-secondary"
        aria-label="{$t('settings.localModels.cancelInstall')} - {entry.display_name}"
        on:click={() => dispatch('cancel', entry.id)}
      >
        {$t('settings.localModels.cancelInstall')}
      </button>
    {/if}
    {#if view.showReviewLicence}
      <button
        type="button"
        class="btn btn-primary"
        aria-label="{$t('settings.localModels.licence.review')} - {entry.display_name}"
        on:click={() => (reviewing = true)}
      >
        {$t('settings.localModels.licence.review')}
      </button>
    {/if}
    {#if view.showInstall}
      <button
        type="button"
        class="btn btn-primary"
        disabled={view.installDisabled}
        aria-label="{$t('settings.localModels.install')} - {entry.display_name}"
        on:click={() => startInstall()}
      >
        {$t('settings.localModels.install')}
      </button>
    {/if}
    {#if view.showActivate}
      <button
        type="button"
        class="btn btn-secondary"
        disabled={view.activateDisabled || switching}
        aria-label="{view.activateInstalls
          ? $t('settings.localModels.downloadAndUse')
          : $t('settings.localModels.activate')} - {entry.display_name}"
        on:click={useModel}
      >
        {view.activateInstalls
          ? $t('settings.localModels.downloadAndUse')
          : $t('settings.localModels.activate')}
      </button>
    {/if}
    {#if view.showUninstall}
      <button
        type="button"
        class="btn btn-secondary"
        disabled={view.uninstallDisabled || switching}
        aria-label="{$t('settings.localModels.uninstall')} - {entry.display_name}"
        on:click={() => dispatch('uninstall', entry.id)}
      >
        {$t('settings.localModels.uninstall')}
      </button>
    {/if}
  </div>

  {#if view.inFlight}
    <div class="progress">
      <ProgressBar
        percent={view.percent}
        ariaLabel={$t('settings.localModels.progressAria', { model: entry.display_name })}
      />
      {#if job && job.status === 'pulling' && job.bytes_total}
        <span class="bytes">
          {$t('settings.localModels.ofBytes', {
            done: formatModelBytes(job.bytes_done, locale),
            total: formatModelBytes(job.bytes_total, locale),
          })}
        </span>
      {/if}
    </div>
  {/if}

  {#if view.showRestartHint}
    <p class="row-hint" data-testid="local-model-restart-{entry.id}">
      {$t('settings.localModels.restartHint')}
    </p>
  {/if}

  {#if shownError}
    <p class="row-error" role="alert">{shownError}</p>
  {/if}
</li>

<RestrictedDownloadDialog
  entry={acknowledging ? entry : null}
  on:confirm={(e) => {
    acknowledging = false;
    dispatch(andUse ? 'installAndUse' : 'install', e.detail);
  }}
  on:close={() => (acknowledging = false)}
/>

<LicenceAcceptDialog
  entry={reviewing ? entry : null}
  on:accepted={() => {
    reviewing = false;
    dispatch('licenceAccepted');
  }}
  on:close={() => (reviewing = false)}
/>

<style>
  .model-row {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: var(--space-2) var(--space-4);
    align-items: center;
    padding: var(--space-3-5) 0;
    border-top: 1px solid var(--border-color);
  }
  .model-row:first-child {
    border-top: none;
  }
  .row-main {
    min-width: 0;
  }
  .identity {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }
  .model-name {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    overflow-wrap: anywhere;
  }
  .facts {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-0-5) var(--space-3-5);
    margin-top: var(--space-1);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    justify-content: flex-end;
  }
  .progress,
  .row-error,
  .row-hint {
    grid-column: 1 / -1;
    margin: 0;
  }
  .row-hint {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }
  .bytes {
    display: block;
    margin-top: var(--space-1);
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }
  .row-error {
    font-size: var(--font-size-sm);
    color: var(--error-text);
  }
  :global([data-theme='dark']) .row-error {
    color: var(--error-text);
  }
  @media (max-width: 640px) {
    .model-row {
      grid-template-columns: 1fr;
    }
    .actions {
      justify-content: flex-start;
    }
  }
</style>
