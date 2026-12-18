<script context="module" lang="ts">
  export type ChipVariant = 'default' | 'success' | 'warning' | 'error' | 'info';
</script>

<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/app/locale';

  /** Visual variant — maps to the app's semantic status colors. */
  export let variant: ChipVariant = 'default';
  /** When true, renders a × button that dispatches `remove`. */
  export let removable = false;
  /** Accessible label for the remove button. Defaults to the translated "Remove". */
  export let removeLabel: string | undefined = undefined;

  $: resolvedRemoveLabel = removeLabel ?? $t('common.remove');

  const dispatch = createEventDispatcher<{ remove: void }>();

  function onRemove() {
    dispatch('remove');
  }
</script>

<span class={`chip chip-${variant}`} class:removable>
  <span class="chip-content"><slot /></span>
  {#if removable}
    <button type="button" class="chip-remove" aria-label={resolvedRemoveLabel} on:click={onRemove}>
      <svg
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2.5"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <line x1="18" y1="6" x2="6" y2="18" />
        <line x1="6" y1="6" x2="18" y2="18" />
      </svg>
    </button>
  {/if}
</span>

<style>
  .chip {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    padding: var(--space-1) var(--space-2-5);
    border-radius: var(--radius-pill);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
    line-height: 1.4;
    white-space: nowrap;
    border: 1px solid transparent;
  }
  .chip.removable {
    padding-inline-end: var(--space-1);
  }
  .chip-content {
    display: inline-flex;
    align-items: center;
  }
  .chip-default {
    background: var(--surface-color);
    border-color: var(--border-color);
    color: var(--text-secondary);
  }
  .chip-success {
    background: rgba(var(--success-color-rgb), 0.12);
    color: var(--success-text);
  }
  .chip-warning {
    background: rgba(var(--warning-color-rgb), 0.14);
    color: var(--warning-text);
  }
  .chip-error {
    background: rgba(var(--error-color-rgb), 0.12);
    color: var(--error-text);
  }
  .chip-info {
    background: rgba(var(--primary-color-rgb), 0.12);
    color: var(--primary-on-surface);
  }
  .chip-remove {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 18px;
    height: 18px;
    padding: 0;
    border: none;
    border-radius: var(--radius-round);
    background: transparent;
    color: inherit;
    cursor: pointer;
    opacity: 0.7;
    transition:
      opacity var(--duration-fast) ease,
      background var(--duration-fast) ease;
  }
  .chip-remove:hover {
    opacity: 1;
    background: color-mix(in srgb, var(--text-color) 10%, transparent);
  }
  .chip-remove:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
    opacity: 1;
  }
</style>
