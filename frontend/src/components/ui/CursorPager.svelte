<!--
  CursorPager.svelte — Previous / Next for a keyset (cursor) paged list.
  The parent owns the data and the `$lib/paging/cursorPages` stack: it reloads on
  `onprevious` / `onnext`. There is no page count: a cursor list has no total to divide.
-->
<script lang="ts">
  import { t } from '$stores/locale';

  export let page: number;
  export let hasPrevious: boolean;
  export let hasNext: boolean;
  export let loading = false;
  export let onprevious: () => void;
  export let onnext: () => void;
</script>

{#if hasPrevious || hasNext}
  <nav class="cursor-pager" aria-label={$t('pagination.nav')} data-testid="cursor-pager">
    <button
      type="button"
      disabled={!hasPrevious || loading}
      aria-label={$t('pagination.previousPage')}
      on:click={onprevious}
      data-testid="cursor-pager-previous"
    >
      {$t('common.previous')}
    </button>
    <span aria-current="page">{$t('pagination.page', { page })}</span>
    <button
      type="button"
      disabled={!hasNext || loading}
      aria-label={$t('pagination.nextPage')}
      on:click={onnext}
      data-testid="cursor-pager-next"
    >
      {$t('common.next')}
    </button>
  </nav>
{/if}

<style>
  .cursor-pager {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-3);
    margin-top: var(--space-4);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .cursor-pager button {
    padding: var(--space-1) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
    color: var(--text-color);
    cursor: pointer;
  }

  .cursor-pager button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .cursor-pager button:focus-visible {
    outline: 2px solid var(--primary-color);
    outline-offset: 2px;
  }

  .cursor-pager button:hover:not(:disabled) {
    background: var(--hover-color);
  }
</style>
