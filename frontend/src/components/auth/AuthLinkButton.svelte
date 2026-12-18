<script lang="ts">
  /** A link-style button for an auth panel; `cancel` mutes it to the secondary colour. */
  export let cancel = false;
  export let disabled = false;
</script>

<button
  type="button"
  class="btn btn-link text-button"
  class:cancel-button={cancel}
  {disabled}
  on:click
>
  <slot />
</button>

<style>
  .text-button {
    padding: var(--space-2);
    font-size: var(--font-size-body);
  }

  .text-button.cancel-button {
    color: var(--text-secondary);
  }

  .text-button.cancel-button:hover {
    color: var(--text-color);
  }
</style>
