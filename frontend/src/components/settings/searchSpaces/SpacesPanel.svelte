<!--
  SpacesPanel.svelte — every recent vector space with its state, health, tenants, documents and size
  (#978 phase 2). Document count and size are null when the cluster could not be read; the row then
  says "Unknown" instead of a zero that would look like an empty space.
-->
<script lang="ts">
  import './searchSpaces.css';
  import Badge from '$components/ui/Badge.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import type { SpaceStat } from '$lib/api/searchSpaces';
  import { healthLabel, spaceStateLabel } from '$lib/settings/searchSpaces';
  import { formatFileSize } from '$lib/utils/formatting';
  import { t } from '$stores/app/locale';

  export let spaces: SpaceStat[];
  export let maxSpaces: number;

  $: liveCount = spaces.filter((s) => s.space.state === 'live').length;
</script>

<section class="ss-panel" data-testid="spaces-panel" aria-labelledby="spaces-title">
  <h4 id="spaces-title" class="ss-panel-title">{$t('settings.searchSpaces.spacesTitle')}</h4>
  <p class="ss-panel-help">
    {$t('settings.searchSpaces.spacesHelp', { live: liveCount, max: maxSpaces })}
  </p>
  {#if spaces.length === 0}
    <EmptyState icon="folder" title={$t('settings.searchSpaces.spacesEmpty')} />
  {:else}
    <div class="ss-table-scroll">
      <table class="ss-table">
        <thead>
          <tr>
            <th scope="col">{$t('settings.searchSpaces.colSpace')}</th>
            <th scope="col">{$t('settings.searchSpaces.colState')}</th>
            <th scope="col">{$t('settings.searchSpaces.colHealth')}</th>
            <th scope="col">{$t('settings.searchSpaces.colTenants')}</th>
            <th scope="col">{$t('settings.searchSpaces.colDocs')}</th>
            <th scope="col">{$t('settings.searchSpaces.colSize')}</th>
          </tr>
        </thead>
        <tbody>
          {#each spaces as row (row.space.uuid)}
            <tr data-testid="space-row">
              <th scope="row">
                {row.space.model}
                <div class="ss-meta">{row.space.dimension}</div>
              </th>
              <td>{spaceStateLabel($t, row.space.state)}</td>
              <td>
                <Badge variant={row.health === 'ok' ? 'success' : 'warning'}>
                  {healthLabel($t, row.health)}
                </Badge>
              </td>
              <td>{row.tenants}</td>
              <td>{row.doc_count ?? $t('common.unknown')}</td>
              <td>
                {row.size_bytes == null ? $t('common.unknown') : formatFileSize(row.size_bytes)}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
</section>
