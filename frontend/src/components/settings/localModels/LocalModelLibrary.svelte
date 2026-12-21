<!--
  LocalModelLibrary.svelte - install, activate and remove local Whisper and Parakeet models (#1246),
  and the live engine's NVIDIA streaming models, through the engine. Mounted on
  the Transcription > Model library tab (TranscriptionSection), for administrators only.

  Every route here is super_admin; the Model library tab is locked for an admin before this
  mounts. The engine runs the install and reports its progress in the catalog, so while one runs
  the catalog is re-read every few seconds; a reload mid-install picks it up the same way. Errors
  are shown as fixed translated sentences chosen by code.
-->
<script lang="ts">
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import LocalModelRow from './LocalModelRow.svelte';
  import StreamingModelList from './StreamingModelList.svelte';
  import { createPoller } from '$lib/utils/poller';
  import {
    cancelLocalModelInstall,
    getLocalModelCatalog,
    installLocalModel,
    setLocalModelPrecision,
    uninstallLocalModel,
    type LocalModelCatalog,
    type PrecisionName,
  } from '$lib/api/localModels';
  import { ASRSettingsApi } from '$lib/api/asrSettings';
  import { apiErrorCode, errorKeyFor, PROFILE_KEYS } from '$lib/settings/localModelView';
  import { toastStore } from '$stores/toast';
  import { locale, t } from '$stores/locale';

  /** An admin who is not a super administrator: read-only, and nothing is requested. */

  const dispatch = createEventDispatcher<{ activated: void }>();
  const POLL_MS = 3000;

  let catalog: LocalModelCatalog | null = null;
  let loading = false;
  let loadError = '';
  let notice = '';
  let rowErrors: Record<string, string> = {};

  let switching = false;
  let activatedModel = '';
  /** The model "Download and use" installs: it becomes the active one once the engine serves it. */
  let useWhenInstalled: string | null = null;
  /** The model whose removal waits for the administrator's confirmation, or null. */
  let removing: string | null = null;

  // While a model installs: start() and stop() are idempotent, so the statement can re-run freely.
  const installPoller = createPoller(() => load(true), { intervalMs: POLL_MS });

  $: installing = catalog?.installing ?? null;
  $: if (installing) installPoller.start();
  $: if (!installing) installPoller.stop();

  function sentenceFor(err: unknown): string {
    return $t(errorKeyFor(apiErrorCode(err)));
  }

  function nameOf(id: string): string {
    const all = [...(catalog?.models ?? []), ...(catalog?.streaming_models ?? [])];
    return all.find((m) => m.id === id)?.display_name ?? id;
  }

  function installOf(next: LocalModelCatalog, id: string) {
    const all = [...next.models, ...(next.streaming_models ?? [])];
    return all.find((m) => m.id === id)?.install ?? null;
  }

  /** Adopt a newer catalog; an install that ended since the last read toasts once. */
  function adopt(next: LocalModelCatalog) {
    const was = catalog?.installing ?? null;
    catalog = next;
    if (!was || next.installing === was) return;
    const model = nameOf(was);
    const ended = installOf(next, was)?.status;
    if (useWhenInstalled === was) switchAfterInstall(next, was);
    if (ended === 'installed')
      toastStore.success($t('settings.localModels.toast.installed', { model }));
    else if (ended === 'failed')
      toastStore.error($t('settings.localModels.toast.failed', { model }));
    else if (ended === 'cancelled')
      toastStore.info($t('settings.localModels.toast.cancelled', { model }));
  }

  async function load(silent = false) {
    if (!silent) loading = true;
    try {
      adopt(await getLocalModelCatalog());
      loadError = '';
    } catch (err) {
      if (!silent || !catalog) loadError = sentenceFor(err);
    } finally {
      loading = false;
    }
  }

  async function startInstall(modelId: string) {
    rowErrors = { ...rowErrors, [modelId]: '' };
    notice = '';
    try {
      const entry = catalog?.models.find((m) => m.id === modelId);
      if (entry?.restricted) await installLocalModel(modelId, entry.licence_id);
      else await installLocalModel(modelId);
    } catch (err) {
      rowErrors = { ...rowErrors, [modelId]: sentenceFor(err) };
    }
    await load(true);
  }

  // "Download and use": the install runs as any other; the switch waits for the engine to serve it.
  async function installAndUse(modelId: string) {
    useWhenInstalled = modelId;
    await startInstall(modelId);
    if (rowErrors[modelId]) useWhenInstalled = null;
    // An install that ended before the catalog was read again is not seen ending by `adopt`.
    else if (catalog && catalog.installing !== modelId) switchAfterInstall(catalog, modelId);
  }

  // The active model changes only once the new one is served, so a failed or cancelled install
  // leaves the model that was active working, and the notice says so.
  function switchAfterInstall(next: LocalModelCatalog, id: string) {
    useWhenInstalled = null;
    if (next.models.find((m) => m.id === id)?.served) void activate(id);
    else notice = $t('settings.localModels.switchKept', { model: nameOf(id) });
  }

  async function cancelInstall(modelId: string) {
    notice = '';
    try {
      await cancelLocalModelInstall(modelId);
    } catch (err) {
      notice = sentenceFor(err);
    }
    await load(true);
  }

  // The engine stops serving the model, then deletes its files; the row then offers Install again.
  async function uninstall(modelId: string) {
    rowErrors = { ...rowErrors, [modelId]: '' };
    notice = '';
    try {
      await uninstallLocalModel(modelId);
      toastStore.success($t('settings.localModels.toast.removed', { model: nameOf(modelId) }));
    } catch (err) {
      rowErrors = { ...rowErrors, [modelId]: sentenceFor(err) };
    }
    await load(true);
  }

  // The engine runs it as a job (an INT8 copy is converted first), polled like an install.
  async function choosePrecision(modelId: string, precision: PrecisionName) {
    rowErrors = { ...rowErrors, [modelId]: '' };
    notice = '';
    try {
      await setLocalModelPrecision(modelId, precision);
    } catch (err) {
      rowErrors = { ...rowErrors, [modelId]: sentenceFor(err) };
    }
    await load(true);
  }

  // Every job names the active model and the engine swaps the model it holds for it, so setting it
  // is the whole switch: nothing restarts.
  async function activate(modelId: string) {
    notice = '';
    activatedModel = '';
    switching = true;
    try {
      await ASRSettingsApi.setLocalModel(modelId);
      activatedModel = modelId;
      await load(true);
      dispatch('activated');
    } catch (err) {
      notice = sentenceFor(err);
      void load(true);
    } finally {
      switching = false;
    }
  }

  onMount(() => {
    void load();
  });

  onDestroy(() => installPoller.stop());
</script>

<div class="library tx-form" data-testid="local-model-library">
  <SettingsCard
    title={$t('settings.localModels.title')}
    description={$t('settings.localModels.description')}
    tooltip={$t('settings.localModels.tip')}
  >
    {#if loading && !catalog}
      <div class="state"><Spinner label={$t('common.loading')} size="medium" /></div>
    {:else if loadError && !catalog}
      <p class="error-text" role="alert">{loadError}</p>
      <button type="button" class="btn btn-secondary" on:click={() => load()}>
        {$t('settings.localModels.retry')}
      </button>
    {:else if catalog}
      <p class="hint profile" data-testid="local-model-profile">
        {$t(PROFILE_KEYS[catalog.profile])}
      </p>
      {#if !catalog.engine_reachable}
        <p class="error-text" role="alert" data-testid="local-model-engine-unreachable">
          {$t('settings.localModels.error.engine_unavailable')}
        </p>
      {/if}
      {#if installing}
        <p class="hint">{$t('settings.localModels.oneAtATime')}</p>
      {/if}
      {#if notice}
        <p class="error-text" role="alert">{notice}</p>
      {/if}

      <ul class="rows" aria-label={$t('settings.localModels.listLabel')}>
        {#each catalog.models as entry (entry.id)}
          <LocalModelRow
            {entry}
            {installing}
            engineReachable={catalog.engine_reachable}
            locale={$locale}
            {switching}
            errorText={rowErrors[entry.id] ?? ''}
            on:install={(e) => startInstall(e.detail)}
            on:installAndUse={(e) => installAndUse(e.detail)}
            on:cancel={(e) => cancelInstall(e.detail)}
            on:activate={(e) => activate(e.detail)}
            on:uninstall={(e) => (removing = e.detail)}
            on:licenceAccepted={() => load(true)}
            on:precision={(e) => choosePrecision(e.detail.modelId, e.detail.precision)}
          />
        {/each}
      </ul>

      {#if catalog.streaming_models && catalog.streaming_models.length > 0}
        <StreamingModelList
          models={catalog.streaming_models}
          {installing}
          engineReachable={catalog.engine_reachable}
          locale={$locale}
          errors={rowErrors}
          on:install={(e) => startInstall(e.detail)}
          on:cancel={(e) => cancelInstall(e.detail)}
          on:uninstall={(e) => (removing = e.detail)}
          on:licenceAccepted={() => load(true)}
        />
      {/if}

      <div
        class="switch-status"
        role="status"
        aria-live="polite"
        data-testid="local-model-switch-status"
      >
        {#if activatedModel}
          <span>{$t('settings.localModels.activated', { model: nameOf(activatedModel) })}</span>
        {/if}
      </div>
    {/if}
  </SettingsCard>
</div>

<ConfirmationModal
  isOpen={removing !== null}
  title={$t('settings.localModels.uninstallConfirm.title', { model: nameOf(removing ?? '') })}
  message={$t('settings.localModels.uninstallConfirm.message')}
  confirmText={$t('settings.localModels.uninstall')}
  variant="danger"
  on:confirm={() => {
    const id = removing;
    removing = null;
    if (id) void uninstall(id);
  }}
  on:cancel={() => (removing = null)}
  on:close={() => (removing = null)}
/>

<style>
  .library {
    margin-top: var(--space-4);
  }
  .rows {
    list-style: none;
    margin: var(--space-2) 0 0;
    padding: 0;
  }
  .hint {
    margin: 0 0 var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }
  .error-text {
    margin: 0 0 var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--error-text);
  }
  :global([data-theme='dark']) .error-text {
    color: var(--error-text);
  }
  .state {
    display: flex;
    justify-content: center;
    padding: var(--space-4);
  }
  .switch-status {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-2);
    margin-top: var(--space-2);
    font-size: var(--font-size-md);
    color: var(--text-color);
  }
  .switch-status:empty {
    display: none;
  }
</style>
