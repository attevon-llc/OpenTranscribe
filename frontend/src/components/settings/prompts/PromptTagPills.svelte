<script lang="ts">
  import '$components/ui/tag-pill.css';

  export let tags: string[];
</script>

<div class="tag-pills">
  {#each tags as tag, i (i)}
    <span class="tag-pill">{tag}</span>
  {/each}
</div>

<style>
  .tag-pills {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    margin-top: var(--space-1-5);
  }

  :global([data-theme='dark']) .tag-pill {
    background: rgba(var(--primary-color-rgb), 0.2);
  }
</style>
