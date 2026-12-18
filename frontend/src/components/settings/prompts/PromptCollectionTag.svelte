<script lang="ts">
  export let name: string;
</script>

<span class="collection-tag">{name}</span>

<style>
  .collection-tag {
    display: inline-flex;
    align-items: center;
    padding: var(--space-0-5) var(--space-2);
    background: rgba(var(--accent-rgb), 0.1);
    color: var(--primary-on-surface);
    border-radius: var(--radius-xl);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-medium);
    white-space: nowrap;
  }

  :global([data-theme='dark']) .collection-tag {
    background: rgba(var(--primary-color-rgb), 0.2);
  }
</style>
