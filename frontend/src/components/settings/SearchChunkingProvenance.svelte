<!--
  SearchChunkingProvenance.svelte — the transcript chunking in force, where each value came
  from, and a warning when the search index was built with other values (#1384).

  Pure display of `chunking` from GET /search/reindex/status.
-->
<script context="module" lang="ts">
  export interface ChunkingValue {
    value: number;
    source: string;
  }

  export interface ChunkingSettings {
    splitter: string;
    target_words: ChunkingValue;
    overlap_words: ChunkingValue;
  }

  export interface ChunkingReport {
    current: ChunkingSettings;
    /** What the live index was built with; null when no build recorded it. */
    built_with: ChunkingSettings | null;
    /** Names of the parameters whose value differs between the two. */
    differs: string[];
  }
</script>

<script lang="ts">
  import Banner from '$components/ui/Banner.svelte';
  import { t } from '$stores/locale';

  export let chunking: ChunkingReport | undefined = undefined;

  const sourceLabel = (source: string) =>
    source === 'environment'
      ? $t('settings.search.chunkingSourceEnvironment')
      : $t('settings.search.chunkingSourceDefault');
</script>

{#if chunking}
  <p class="chunking-line" data-testid="chunking-line">
    <span class="chunking-title">{$t('settings.search.chunkingTitle')}</span>
    {$t('settings.search.chunkingLine', {
      target: chunking.current.target_words.value,
      targetSource: sourceLabel(chunking.current.target_words.source),
      overlap: chunking.current.overlap_words.value,
      overlapSource: sourceLabel(chunking.current.overlap_words.source),
    })}
  </p>
  {#if chunking.built_with && chunking.differs.length > 0}
    <Banner tone="warning" testid="chunking-mismatch">
      {$t('settings.search.chunkingMismatch', {
        target: chunking.built_with.target_words.value,
        overlap: chunking.built_with.overlap_words.value,
      })}
    </Banner>
  {/if}
{/if}

<style>
  .chunking-line {
    margin: 0 0 var(--space-3);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .chunking-title {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    margin-inline-end: var(--space-1);
  }
</style>
