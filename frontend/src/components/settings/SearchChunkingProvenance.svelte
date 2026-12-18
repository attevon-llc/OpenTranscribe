<!--
  SearchChunkingProvenance.svelte — a warning when the search index was built with other
  transcript chunking values than the ones in force (#1384). The values are edited in
  SearchChunkingSettings.

  Pure display of `chunking` from GET /search/reindex/status.
-->
<script context="module" lang="ts">
  export interface ChunkingValue {
    value: number;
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
  import { t } from '$stores/app/locale';

  export let chunking: ChunkingReport | undefined = undefined;
</script>

{#if chunking}
  {#if chunking.built_with && chunking.differs.length > 0}
    <Banner tone="warning" testid="chunking-mismatch">
      {$t('settings.search.chunkingMismatch', {
        target: chunking.built_with.target_words.value,
        overlap: chunking.built_with.overlap_words.value,
      })}
    </Banner>
  {/if}
{/if}
