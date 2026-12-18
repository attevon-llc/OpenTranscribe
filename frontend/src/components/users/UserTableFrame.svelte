<script>
  /** Extra class on the `<table>` (the account table adds `user-management-table`). */
  export let tableClass = '';
</script>

<div class="table-scroll-wrapper">
  <table class={tableClass ? `users-table ${tableClass}` : 'users-table'}>
    <thead>
      <tr><slot name="head" /></tr>
    </thead>
    <tbody><slot /></tbody>
  </table>
</div>

<style>
  .table-scroll-wrapper {
    overflow-x: auto;
    -webkit-overflow-scrolling: touch;
  }

  .users-table {
    width: 100%;
    border-collapse: collapse;
    background-color: var(--card-background);
    border-radius: var(--radius-md);
    overflow: hidden;
    box-shadow: var(--card-shadow);
  }

  /* Rows and cells come from the slots, so they are reached with :global under the table. */
  .users-table :global(th),
  .users-table :global(td) {
    padding: var(--space-3);
    border-bottom: 1px solid var(--border-color);
    text-align: start;
    color: var(--text-color);
    font-size: var(--settings-help-size);
  }

  .users-table :global(th) {
    background-color: var(--table-header-bg);
    font-weight: var(--font-weight-semibold);
  }

  .users-table :global(tr:hover) {
    background-color: var(--table-row-hover);
  }

  .users-table :global(.table-actions) {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1-5);
  }

  /* Base icon button styles */
  .users-table :global(.icon-button) {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    padding: 0;
    border: none;
    border-radius: var(--radius-md);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .users-table :global(.icon-button svg) {
    flex-shrink: 0;
  }

  .users-table :global(.icon-button:disabled) {
    opacity: 0.5;
    cursor: not-allowed;
  }

  /* Delete button - red */
  .users-table :global(.delete-button) {
    background-color: var(--error-bg);
    color: var(--error-text);
  }

  .users-table :global(.delete-button:hover:not(:disabled)) {
    background-color: var(--error-solid);
    color: var(--text-on-solid);
    transform: scale(1.05);
  }

  .users-table :global(.delete-button:active:not(:disabled)) {
    transform: scale(0.95);
  }

  @media (max-width: 768px) {
    .users-table {
      min-width: 600px;
    }

    .users-table :global(th),
    .users-table :global(td) {
      white-space: nowrap;
      padding: var(--space-2);
      font-size: var(--settings-badge-size);
    }

    .users-table :global(.table-actions) {
      width: 100%;
    }

    .users-table :global(.icon-button) {
      width: 36px;
      height: 36px;
    }
  }
</style>
