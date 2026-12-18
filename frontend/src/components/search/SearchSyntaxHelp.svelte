<script lang="ts">
  import { t } from '$stores/app/locale';
  import { anchoredPanel } from '$lib/actions/anchoredPanel';

  // The documented operators; the backend parser (services/search/query_syntax.py) is the
  // source of truth. Each row is a literal example plus its translated meaning.
  const ROWS: { example: string; key: string }[] = [
    { example: '"next quarter"', key: 'searchSyntax.phrase' },
    { example: '-budget', key: 'searchSyntax.exclude' },
    { example: 'roadmap OR plan', key: 'searchSyntax.or' },
    { example: 'speaker:"Ana María"', key: 'searchSyntax.speaker' },
    { example: 'tag:legal', key: 'searchSyntax.tag' },
    { example: 'collection:Interviews', key: 'searchSyntax.collection' },
    { example: 'date:2026-11  date:>2026-01-01  date:2026-01..2026-03', key: 'searchSyntax.date' },
    { example: 'type:audio', key: 'searchSyntax.type' },
    { example: 'lang:en', key: 'searchSyntax.lang' },
  ];

  let open = false;
  let root: HTMLElement;
  let button: HTMLButtonElement;
  // Portaled to <body> by anchoredPanel, so outside `root`.
  let panel: HTMLElement | null = null;
  const panelId = `search-syntax-help-${Math.random().toString(36).slice(2, 8)}`;

  function onWindowClick(event: MouseEvent) {
    const target = event.target as Node;
    if (open && root && !root.contains(target) && !panel?.contains(target)) open = false;
  }

  function onKeydown(event: KeyboardEvent) {
    if (open && event.key === 'Escape') {
      open = false;
      event.stopPropagation();
    }
  }
</script>

<svelte:window on:click={onWindowClick} on:keydown={onKeydown} />

<div class="syntax-help" bind:this={root}>
  <button
    type="button"
    class="help-button"
    bind:this={button}
    aria-expanded={open}
    aria-controls={panelId}
    aria-label={$t('searchSyntax.label')}
    title={$t('searchSyntax.label')}
    on:click={() => (open = !open)}
  >
    ?
  </button>
  {#if open}
    <div
      class="help-panel"
      id={panelId}
      role="region"
      aria-label={$t('searchSyntax.title')}
      bind:this={panel}
      use:anchoredPanel={{ anchor: button, width: 'content', edge: 'end' }}
    >
      <h2 class="help-title">{$t('searchSyntax.title')}</h2>
      <dl class="help-list">
        {#each ROWS as row (row.key)}
          <dt><code dir="ltr">{row.example}</code></dt>
          <dd>{$t(row.key)}</dd>
        {/each}
      </dl>
    </div>
  {/if}
</div>

<style>
  .syntax-help {
    position: relative;
    display: inline-flex;
    align-items: center;
  }

  .help-button {
    width: var(--space-8);
    height: var(--space-8);
    border-radius: var(--radius-round);
    border: 1px solid var(--border-color);
    background: var(--surface-color);
    color: var(--text-secondary);
    font-weight: var(--font-weight-semibold);
    cursor: pointer;
  }

  .help-button:hover,
  .help-button[aria-expanded='true'] {
    color: var(--primary-on-surface);
    border-color: var(--primary-color);
  }

  /* Placed by anchoredPanel: fixed on <body>, flips above, scrolls when short on room. */
  .help-panel {
    inline-size: min(28rem, 90vw);
    overflow-y: auto;
    padding: var(--space-3) var(--space-4);
    background: var(--surface-color);
    color: var(--text-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: var(--dropdown-shadow);
  }

  .help-title {
    margin: 0 0 var(--space-2);
    font-size: var(--font-size-sm);
  }

  .help-list {
    margin: 0;
    display: grid;
    gap: var(--space-1) var(--space-3);
    font-size: var(--font-size-xs);
  }

  .help-list dt {
    margin-block-start: var(--space-2);
  }

  .help-list dd {
    margin: 0;
    color: var(--text-secondary);
  }

  code {
    font-family: var(--font-mono);
    color: var(--primary-on-surface);
  }
</style>
