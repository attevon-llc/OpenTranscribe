<!--
  OrgSearchModelPanel.svelte — an organization administrator's embedding model (#978 phase 2).

  Shows the model the organization is searched with, the language mix of its files beside the
  committed benchmark scores (never measured live), the models the platform allows, and what a move
  does before it starts. Changing the model re-embeds every file of the organization; search keeps
  using the current model until the move finishes, and the move can be rolled back inside its
  retention window. The organization comes from the session on the server; there is no organization
  parameter. The server decides every outcome, this renders it.
-->
<script lang="ts">
  import './searchSpaces/searchSpaces.css';
  import { onDestroy, onMount } from 'svelte';
  import Badge from '$components/ui/Badge.svelte';
  import Banner from '$components/ui/Banner.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import FormField from '$components/ui/FormField.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import {
    OrgSearchModelApi,
    type LanguageMix,
    type TenantSearchModel,
  } from '$lib/api/searchSpaces';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { embeddingModelText } from '$lib/i18n/backendLabels';
  import { moveErrorMessage, runStateLabel } from '$lib/settings/searchSpaces';
  import { getErrorStatus } from '$lib/utils/apiError';
  import { formatDateTime } from '$lib/utils/formatting';
  import { createPoller } from '$lib/utils/poller';
  import { locale, t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  const confirmDialog = createConfirmDialog();
  const { isOpen, title, message, confirmText, variant } = confirmDialog;

  let view: TenantSearchModel | null = null;
  let mix: LanguageMix | null = null;
  let loading = true;
  let unavailable = false;
  let loadFailed = false;
  let selected = '';
  let busy = false;
  const poller = createPoller(() => reload(), { intervalMs: 10000 });

  $: currentCatalog = view ? `huggingface/${view.current_space.model}` : '';
  $: choices = (view?.allowed_models ?? []).filter((m) => m !== currentCatalog);
  $: if (!choices.includes(selected)) selected = choices[0] ?? '';
  $: open = view?.open_run ?? null;
  $: if (open?.state === 'building' || open?.state === 'rolling_back') poller.start();
  $: if (!open || (open.state !== 'building' && open.state !== 'rolling_back')) poller.stop();

  const name = (id: string) => embeddingModelText($t, id, 'name', id.split('/').pop() ?? id);
  const percent = (value: number) => `${Math.round(value * 10) / 10}`;

  async function reload() {
    try {
      view = await OrgSearchModelApi.get();
    } catch (error) {
      console.error('Failed to refresh the organization search model:', error);
    }
  }

  async function load() {
    loading = true;
    unavailable = false;
    loadFailed = false;
    try {
      [view, mix] = await Promise.all([OrgSearchModelApi.get(), OrgSearchModelApi.languageMix()]);
    } catch (error) {
      console.error('Failed to load the organization search model:', error);
      const status = getErrorStatus(error);
      if (status === 403 || status === 404) unavailable = true;
      else loadFailed = true;
    } finally {
      loading = false;
    }
  }

  async function run(action: () => Promise<void>, ok: string, fail: string) {
    busy = true;
    try {
      await action();
      toastStore.success($t(ok));
      await reload();
    } catch (error) {
      toastStore.error(moveErrorMessage(error, $t, $t(fail)));
    } finally {
      busy = false;
    }
  }

  function ask() {
    confirmDialog.request(
      $t('orgSearchModel.confirmTitle'),
      $t('orgSearchModel.confirmMessage', {
        model: name(selected),
        files: mix?.total_files ?? 0,
      }),
      () =>
        run(
          () => OrgSearchModelApi.start(selected),
          'orgSearchModel.started',
          'orgSearchModel.startFailed'
        ),
      { confirmText: $t('orgSearchModel.confirmButton') }
    );
  }

  onMount(load);
  onDestroy(() => poller.stop());
</script>

<div class="org-search-model" data-testid="org-search-model-panel">
  <p class="ss-panel-help">{$t('orgSearchModel.description')}</p>
  {#if loading}
    <SettingsSkeleton variant="rows" count={2} label={$t('common.loading')} />
  {:else if unavailable}
    <Banner tone="neutral">{$t('orgSearchModel.unavailable')}</Banner>
  {:else if loadFailed || !view}
    <p class="ss-error" role="alert">{$t('orgSearchModel.loadError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else}
    <dl class="current">
      <dt>{$t('orgSearchModel.current')}</dt>
      <dd data-testid="org-current-model">{name(currentCatalog)}</dd>
    </dl>

    {#if mix}
      <div class="mix" data-testid="org-language-mix">
        {#if mix.non_english_percent == null}
          <p>{$t('orgSearchModel.mixUnknown')}</p>
        {:else}
          <p>{$t('orgSearchModel.mixShare', { percent: percent(mix.non_english_percent) })}</p>
          {#if mix.suggest_multilingual}
            <Banner tone="info">
              {$t('orgSearchModel.mixSuggestion', {
                benchmark: mix.multilingual_baseline.benchmark,
                metric: mix.multilingual_baseline.metric,
                multilingual: mix.multilingual_baseline.value.toFixed(3),
                english: mix.english_baseline.value.toFixed(3),
              })}
            </Banner>
          {/if}
        {/if}
      </div>
    {/if}

    {#if open}
      <Banner
        tone={open.state === 'failed' ? 'error' : 'info'}
        title={$t('orgSearchModel.runTitle')}
      >
        <div data-testid="org-open-run">
          {$t('orgSearchModel.runLine', {
            model: open.target_space?.model ?? '—',
            state: runStateLabel($t, open.state),
          })}
        </div>
        {#if open.retention_ends_at}
          <div class="meta">
            {$t('settings.searchSpaces.retentionEnds', {
              time: formatDateTime(open.retention_ends_at, '', $locale),
            })}
          </div>
        {/if}
        <svelte:fragment slot="actions">
          {#if open.can_cancel}
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              disabled={busy}
              on:click={() =>
                run(
                  OrgSearchModelApi.cancel,
                  'settings.searchSpaces.cancelled',
                  'settings.searchSpaces.actionFailed'
                )}
            >
              {$t('settings.searchSpaces.cancelRun')}
            </button>
          {/if}
          {#if open.can_rollback}
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              disabled={busy}
              on:click={() =>
                run(
                  OrgSearchModelApi.rollback,
                  'settings.searchSpaces.rollbackQueued',
                  'settings.searchSpaces.actionFailed'
                )}
            >
              {$t('settings.searchSpaces.rollbackRun')}
            </button>
          {/if}
        </svelte:fragment>
      </Banner>
    {:else if choices.length === 0}
      <Banner tone="neutral">{$t('orgSearchModel.noChoices')}</Banner>
    {:else}
      <FormField id="org-search-model-select" label={$t('orgSearchModel.choicesLabel')}>
        <select
          id="org-search-model-select"
          class="form-control"
          bind:value={selected}
          disabled={busy}
        >
          {#each choices as id (id)}
            <option value={id}>{name(id)}</option>
          {/each}
        </select>
      </FormField>
      <p class="meta" data-testid="org-move-estimate">
        {$t('orgSearchModel.estimate', { files: mix?.total_files ?? 0 })}
      </p>
      <button type="button" class="btn btn-primary" disabled={busy || !selected} on:click={ask}>
        {#if busy}<Spinner size="small" />{/if}
        {$t('orgSearchModel.confirmButton')}
      </button>
    {/if}

    {#if view.recent_runs.length > 0}
      <h4 class="history-title">{$t('orgSearchModel.history')}</h4>
      <ul class="settings-item-list">
        {#each view.recent_runs as run (run.uuid)}
          <li class="settings-item-row" data-testid="org-run-row">
            <div class="settings-item-text">
              <strong>{run.target_space?.model ?? '—'}</strong>
              <span class="meta">{formatDateTime(run.created_at, '', $locale)}</span>
            </div>
            <Badge variant={run.state === 'failed' ? 'error' : 'default'}>
              {runStateLabel($t, run.state)}
            </Badge>
          </li>
        {/each}
      </ul>
    {/if}
  {/if}
</div>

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

<style>
  .org-search-model {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    padding: var(--space-1) 0;
  }

  .current {
    margin: 0;
    display: grid;
    gap: var(--space-0-5);
  }

  .current dt {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .current dd {
    margin: 0;
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .mix p {
    margin: 0 0 var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }

  .meta {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .history-title {
    margin: 0;
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }
</style>
