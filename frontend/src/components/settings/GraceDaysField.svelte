<!--
  GraceDaysField.svelte — a "days of grace" number input with its Save button and hint, shared by
  the two admin cards that edit an erasure grace period.
-->
<script lang="ts">
  export let id: string;
  export let label: string;
  export let saveLabel: string;
  export let hint: string;
  export let max: number;
  export let value: number;
  export let disabled = false;
  export let onSave: () => void;
</script>

<div class="grace">
  <label for={id}>{label}</label>
  <input {id} type="number" class="form-control" min="0" {max} bind:value />
  <button type="button" class="btn btn-secondary" {disabled} on:click={onSave}>
    {saveLabel}
  </button>
  <span class="hint">{hint}</span>
</div>

<style>
  .grace {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }

  .grace input {
    width: 5rem;
    padding: var(--space-1-5) var(--space-2);
  }

  .hint {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
</style>
