<script lang="ts">
  import { t } from '$stores/locale';
  import type { SummaryPrompt } from '$lib/api/prompts';
  import PromptCollectionTag from './PromptCollectionTag.svelte';

  export let collections: NonNullable<SummaryPrompt['linked_collections']>;
</script>

<div class="linked-collections">
  <span class="linked-label">{$t('prompts.usedByCollections')}:</span>
  {#each collections as col (col.uuid)}
    <PromptCollectionTag name={col.name} />
  {/each}
</div>

<style>
  .linked-collections {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1-5);
    margin-top: var(--space-1-5);
    font-size: var(--settings-help-size);
  }

  .linked-label {
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
    white-space: nowrap;
  }
</style>
