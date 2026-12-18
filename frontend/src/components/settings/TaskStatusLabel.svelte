<!--
  The status cell of an admin task table: the translated word, or on a narrow screen the status
  glyph named for screen readers. A status with no glyph keeps its word at every width.
-->
<script lang="ts">
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { taskStatusIcon } from '$lib/ui/menuIcons';

  export let status: string | null;
  /** The translated status: the visible text, or the glyph's accessible name. */
  export let label: string;
  /** Narrow screen: show the glyph where the status has one. */
  export let compact = false;

  $: icon = compact ? taskStatusIcon(status) : null;
</script>

{#if icon}<span class="status-glyph" role="img" aria-label={label} title={label}>
    <MenuIcon name={icon} size="xs" />
  </span>{:else}{label}{/if}

<style>
  .status-glyph {
    display: inline-flex;
    align-items: center;
  }
</style>
