<script module lang="ts">
  import type { BulkTagAction } from '$lib/types/tag';

  /** How many files an add or remove changed, left alone, or refused. */
  export interface BulkTagTally {
    changed: number;
    unchanged: number;
    failed: number;
  }

  /** What one submit did: the direction, what was typed, the tag that was actually used, and the tally. */
  export interface BulkTagSummary extends BulkTagTally {
    action: BulkTagAction;
    typed: string;
    name: string;
  }
</script>

<script lang="ts">
  import { t } from '$stores/app/locale';

  const { summary }: { summary: BulkTagSummary } = $props();

  const adding = $derived(summary.action === 'add_tag');
</script>

<section class="result" role="status" aria-live="polite">
  <h3>{$t('gallery.bulk.tagModal.resultTitle')}</h3>
  {#if summary.name !== summary.typed}
    <p>{$t('gallery.bulk.tagModal.resolved', { name: summary.name, typed: summary.typed })}</p>
  {/if}
  <p>
    {$t(adding ? 'gallery.bulk.tagModal.addedCount' : 'gallery.bulk.tagModal.removedCount', {
      count: summary.changed,
      name: summary.name,
    })}
  </p>
  {#if summary.unchanged > 0}
    <p>
      {$t(
        adding
          ? 'gallery.bulk.tagModal.alreadyPresentCount'
          : 'gallery.bulk.tagModal.notPresentCount',
        { count: summary.unchanged }
      )}
    </p>
  {/if}
  {#if summary.failed > 0}
    <p class="failed">{$t('gallery.bulk.tagModal.failedCount', { count: summary.failed })}</p>
  {/if}
</section>

<style>
  .result {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-secondary);
    font-size: var(--font-size-sm);
  }

  .result h3 {
    margin: 0;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
  }

  .result p {
    margin: 0;
  }

  .result .failed {
    color: var(--warning-text);
  }
</style>
