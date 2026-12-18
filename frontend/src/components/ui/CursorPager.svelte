<!--
  CursorPager.svelte — Previous / Next for a keyset (cursor) paged list.
  The parent owns the data and the `$lib/paging/cursorPages` stack: it reloads on
  `onprevious` / `onnext`. There is no page count: a cursor list has no total to divide.
  Styled by `.cursor-pager` in `$styles/utilities.css`: a component style block here would be one more
  CSS file name in the entry chunk's preload table (`scripts/check-bundle-budget.mjs`).
-->
<script lang="ts">
  import { t } from '$stores/app/locale';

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
