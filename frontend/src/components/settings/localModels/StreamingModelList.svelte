<!--
  StreamingModelList.svelte - the NVIDIA streaming models of the live engine, in the model library.
  Each row shows the model, its licence, the engine's install and whether the engine serves live
  sessions on it. The licence is reviewed and accepted here (LicenceAcceptDialog); once it is, the
  row installs the model through the engine like any other. Presentational apart from the
  acceptance: the library owns the install requests and re-reads the catalog.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import ProgressBar from '$components/ui/ProgressBar.svelte';
  import LicenceAcceptDialog from './LicenceAcceptDialog.svelte';
  import type { LicensedEntry, StreamingModelEntry } from '$lib/api/localModels';
  import { formatModelBytes } from '$lib/settings/localModelView';
  import { streamingRowView } from '$lib/settings/streamingModelView';
  import { t } from '$stores/app/locale';

  export let models: StreamingModelEntry[];
  export let locale = 'en';
  /** The model whose install runs now (one at a time), or null. */
  export let installing: string | null = null;
  export let engineReachable = true;
  /** Translated sentences of refused requests, by model id. */
  export let errors: Record<string, string> = {};

  const dispatch = createEventDispatcher<{
    licenceAccepted: void;
    install: string;
    cancel: string;
    uninstall: string;
  }>();
  let reviewing: LicensedEntry | null = null;

  function review(entry: StreamingModelEntry) {
    reviewing = {
      id: entry.id,
      display_name: entry.display_name,
      licence_id: entry.licence_name,
      licence_url: entry.licence_url,
      licence_version: entry.licence_version,
    };
  }

  function accepted() {
    reviewing = null;
    dispatch('licenceAccepted');
  }
</script>

<section class="streaming" data-testid="streaming-models">
  <h4>{$t('settings.localModels.streaming.title')}</h4>
  <p class="hint">{$t('settings.localModels.streaming.description')}</p>
  <ul class="rows" aria-label={$t('settings.localModels.streaming.title')}>
    {#each models as entry (entry.id)}
      {@const view = streamingRowView(entry)}
      <li class="model-row" data-testid="streaming-model-{entry.id}">
        <div class="identity">
          <span class="model-name">{entry.display_name}</span>
          <Badge variant={view.variant}>{$t(view.statusKey)}</Badge>
          <Badge variant="default" title={entry.licence_id}>{entry.licence_name}</Badge>
        </div>
        <div class="facts">
          <span>
            {$t('settings.localModels.size', {
              size: formatModelBytes(entry.approx_bytes, locale),
            })}
          </span>
          <span>
            {$t('settings.localModels.languageCount', { languages: entry.language_count })}
          </span>
          <a href={entry.model_card_url} target="_blank" rel="noopener noreferrer external">
            {$t('settings.localModels.streaming.modelCard')}
          </a>
        </div>
        {#if view.showCancel}
          <ProgressBar
            percent={view.percent}
            ariaLabel={$t('settings.localModels.progressAria', { model: entry.display_name })}
          />
        {/if}
        {#if view.showRestartHint}
          <p class="hint" data-testid="streaming-restart-{entry.id}">
            {$t('settings.localModels.restartHint')}
          </p>
        {/if}
        {#if errors[entry.id] || view.errorKey}
          <p class="row-error" role="alert">{errors[entry.id] || $t(view.errorKey ?? '')}</p>
        {/if}
        {#if view.showInstall || view.showCancel}
          <div class="actions">
            {#if view.showInstall}
              <button
                type="button"
                class="btn btn-primary"
                disabled={installing !== null || !engineReachable}
                aria-label="{$t('settings.localModels.install')} - {entry.display_name}"
                on:click={() => dispatch('install', entry.id)}
              >
                {$t('settings.localModels.install')}
              </button>
            {:else}
              <button
                type="button"
                class="btn btn-secondary"
                aria-label="{$t('settings.localModels.cancelInstall')} - {entry.display_name}"
                on:click={() => dispatch('cancel', entry.id)}
              >
                {$t('settings.localModels.cancelInstall')}
              </button>
            {/if}
          </div>
        {/if}
        {#if view.showUninstall}
          <div class="actions">
            <button
              type="button"
              class="btn btn-secondary"
              disabled={installing !== null || !engineReachable}
              aria-label="{$t('settings.localModels.uninstall')} - {entry.display_name}"
              on:click={() => dispatch('uninstall', entry.id)}
            >
              {$t('settings.localModels.uninstall')}
            </button>
          </div>
        {/if}
        {#if view.showReviewLicence}
          <div class="actions">
            <button
              type="button"
              class="btn btn-primary"
              aria-label="{$t('settings.localModels.licence.review')} - {entry.display_name}"
              on:click={() => review(entry)}
            >
              {$t('settings.localModels.licence.review')}
            </button>
          </div>
        {/if}
      </li>
    {/each}
  </ul>
</section>

<LicenceAcceptDialog entry={reviewing} on:accepted={accepted} on:close={() => (reviewing = null)} />

<style>
  .streaming {
    margin-top: var(--space-4);
  }
  h4 {
    margin: 0 0 var(--space-1);
    color: var(--text-color);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
  }
  .rows {
    list-style: none;
    margin: var(--space-2) 0 0;
    padding: 0;
  }
  .model-row {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
    padding: var(--space-3) var(--space-4);
    margin-bottom: var(--space-2);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-color);
  }
  .identity,
  .facts {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }
  .model-name {
    color: var(--text-color);
    font-weight: var(--font-weight-medium);
  }
  .facts {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
  .facts a {
    color: var(--primary-on-surface);
  }
  .hint {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }
  .row-error {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--error-text);
  }
  .actions {
    display: flex;
    justify-content: flex-end;
  }
</style>
