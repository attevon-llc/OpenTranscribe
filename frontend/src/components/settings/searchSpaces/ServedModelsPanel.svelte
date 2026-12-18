<!--
  ServedModelsPanel.svelte — the embedding models the configured servers answer for now (#978 phase 2).

  One row per registry slot: the model, its vector width and precision, how many servers serve it
  (replicas), how many tenants use it, and what it costs in memory. Memory comes from the
  catalog's measured sizes; until they are measured the row says so rather than guessing.
-->
<script lang="ts">
  import './searchSpaces.css';
  import type { ServedSlot } from '$lib/api/searchSpaces';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import { embeddingModelText } from '$lib/i18n/backendLabels';
  import { t } from '$stores/app/locale';

  export let slots: ServedSlot[];

  function memory(slot: ServedSlot): string {
    if (slot.ram_mb_cpu == null && slot.vram_mb_fp32 == null && slot.vram_mb_fp16 == null) {
      return $t('settings.searchSpaces.memoryUnmeasured');
    }
    const parts: string[] = [];
    if (slot.ram_mb_cpu != null)
      parts.push($t('settings.searchSpaces.ramMb', { mb: slot.ram_mb_cpu }));
    const vram = slot.dtype_class === 'fp16' ? slot.vram_mb_fp16 : slot.vram_mb_fp32;
    if (vram != null) parts.push($t('settings.searchSpaces.vramMb', { mb: vram }));
    return parts.join(' · ');
  }

  const label = (slot: ServedSlot) =>
    slot.catalog_name ? embeddingModelText($t, slot.catalog_name, 'name', slot.model) : slot.model;
</script>

<section class="ss-panel" data-testid="served-models-panel" aria-labelledby="served-models-title">
  <h4 id="served-models-title" class="ss-panel-title">{$t('settings.searchSpaces.servedTitle')}</h4>
  <p class="ss-panel-help">{$t('settings.searchSpaces.servedHelp')}</p>
  {#if slots.length === 0}
    <EmptyState
      icon="cpu"
      title={$t('settings.searchSpaces.servedEmptyTitle')}
      description={$t('settings.searchSpaces.servedEmptyDescription')}
    />
  {:else}
    <div class="ss-table-scroll">
      <table class="ss-table">
        <thead>
          <tr>
            <th scope="col">{$t('settings.searchSpaces.colModel')}</th>
            <th scope="col">{$t('settings.searchSpaces.colDimension')}</th>
            <th scope="col">{$t('settings.searchSpaces.colDtype')}</th>
            <th scope="col">{$t('settings.searchSpaces.colReplicas')}</th>
            <th scope="col">{$t('settings.searchSpaces.colTenants')}</th>
            <th scope="col">{$t('settings.searchSpaces.colMemory')}</th>
            <th scope="col">{$t('settings.searchSpaces.colFingerprint')}</th>
          </tr>
        </thead>
        <tbody>
          {#each slots as slot (slot.fingerprint)}
            <tr data-testid="served-slot">
              <th scope="row">{label(slot)}</th>
              <td>{slot.dimension}</td>
              <td>{slot.dtype_class}</td>
              <td>{slot.replicas}</td>
              <td>{slot.tenants}</td>
              <td>{memory(slot)}</td>
              <td><code title={slot.fingerprint}>{slot.fingerprint.slice(0, 8)}</code></td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
</section>
