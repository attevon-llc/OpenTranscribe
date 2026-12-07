<script lang="ts">
  export let isOpen = false;
  export let onClose: () => void = () => {};
</script>

{#if isOpen}
  <div data-testid="import-dialog-stub">
    <button type="button" on:click={onClose}>close</button>
  </div>
{/if}
