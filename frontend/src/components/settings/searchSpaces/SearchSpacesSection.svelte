<!--
  SearchSpacesSection.svelte — the platform administrator's embedding-model screens (#978 phase 2):
  served models, spaces, the personal scope's model, the organization allow-list and the runs.

  Owns the one read (`GET /search/spaces`) and hands it down; a change in any panel (a move
  started, a run cancelled or rolled back, the allow-list saved) reloads it. The server decides what
  is possible; with the search provider not set to `remote` it refuses every move, and the banner
  says so before anyone tries.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import Banner from '$components/ui/Banner.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { SearchSpacesApi, type SearchSpacesOverview } from '$lib/api/searchSpaces';
  import { t } from '$stores/app/locale';
  import AllowListPanel from './AllowListPanel.svelte';
  import PersonalModelPanel from './PersonalModelPanel.svelte';
  import ServedModelsPanel from './ServedModelsPanel.svelte';
  import SpaceRunsPanel from './SpaceRunsPanel.svelte';
  import SpacesPanel from './SpacesPanel.svelte';

  let overview: SearchSpacesOverview | null = null;
  let loading = true;
  let loadFailed = false;
  let runsPanel: SpaceRunsPanel;

  async function load() {
    try {
      overview = await SearchSpacesApi.overview();
      loadFailed = false;
    } catch (error) {
      console.error('Failed to load the search spaces:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  // A started move shows up in the runs list at once, not on its next poll.
  async function changed() {
    await load();
    await runsPanel?.refresh();
  }

  onMount(load);
</script>

<div data-testid="search-spaces-section">
  {#if loading}
    <SettingsSkeleton variant="rows" count={3} label={$t('common.loading')} />
  {:else if loadFailed || !overview}
    <p class="load-error" role="alert">{$t('settings.searchSpaces.loadFailed')}</p>
    <button type="button" class="btn btn-secondary btn-sm" on:click={load}>
      {$t('common.retry')}
    </button>
  {:else}
    {#if overview.provider !== 'remote'}
      <Banner tone="neutral">{$t('settings.searchSpaces.refusal.provider_not_remote')}</Banner>
    {/if}
    <ServedModelsPanel slots={overview.slots} />
    <SpacesPanel spaces={overview.spaces} maxSpaces={overview.max_spaces} />
    <PersonalModelPanel {overview} on:changed={changed} />
    <AllowListPanel
      catalogModels={overview.catalog_models}
      allowedModels={overview.allowed_models ?? null}
      on:changed={changed}
    />
    <SpaceRunsPanel bind:this={runsPanel} on:changed={changed} />
  {/if}
</div>

<style>
  .load-error {
    margin: 0 0 var(--space-2);
    color: var(--error-text);
    font-size: var(--settings-help-size);
  }
</style>
