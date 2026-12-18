<script lang="ts">
  export let label: string;
  export let value: string;
  export let status: 'green' | 'yellow' | 'red' | 'blue' | 'neutral' = 'neutral';
</script>

<div
  class="status-chip"
  class:green={status === 'green'}
  class:yellow={status === 'yellow'}
  class:red={status === 'red'}
  class:blue={status === 'blue'}
>
  <span class="chip-dot"></span>
  <span class="chip-label">{label}</span>
  <span class="chip-value">{value}</span>
</div>

<style>
  .status-chip {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    padding: var(--space-1) var(--space-2-5);
    border-radius: var(--radius-3xl);
    font-size: var(--font-size-xs);
    border: 1px solid var(--border-color);
    background: var(--surface-color);
    white-space: nowrap;
  }

  .chip-dot {
    width: 6px;
    height: 6px;
    border-radius: var(--radius-round);
    flex-shrink: 0;
    background: var(--text-secondary);
  }

  .chip-label {
    color: var(--text-secondary);
    font-weight: var(--font-weight-regular);
  }

  .chip-value {
    color: var(--text-color);
    font-weight: var(--font-weight-semibold);
  }

  /* Green */
  .status-chip.green {
    border-color: rgba(var(--success-color-rgb), 0.3);
    background: rgba(var(--success-color-rgb), 0.08);
  }
  .status-chip.green .chip-dot {
    background: var(--success-color);
  }

  /* Yellow */
  .status-chip.yellow {
    border-color: rgba(var(--warning-color-rgb), 0.3);
    background: rgba(var(--warning-color-rgb), 0.08);
  }
  .status-chip.yellow .chip-dot {
    background: var(--warning-color);
  }

  /* Red */
  .status-chip.red {
    border-color: rgba(var(--error-color-rgb), 0.3);
    background: rgba(var(--error-color-rgb), 0.08);
  }
  .status-chip.red .chip-dot {
    background: var(--error-color);
  }

  /* Blue */
  .status-chip.blue {
    border-color: rgba(var(--accent-rgb), 0.3);
    background: rgba(var(--accent-rgb), 0.08);
  }
  .status-chip.blue .chip-dot {
    background: var(--primary-color);
  }
</style>
