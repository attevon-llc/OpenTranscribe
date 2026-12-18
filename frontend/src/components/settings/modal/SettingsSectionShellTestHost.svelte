<script lang="ts">
  import SettingsSectionShell from './SettingsSectionShell.svelte';

  export let title = '';
  export let description = '';
  export let tip = false;
</script>

{#if tip}
  <SettingsSectionShell {title} {description}>
    <span slot="tip" data-testid="tip">?</span>
    <span>body</span>
  </SettingsSectionShell>
{:else}
  <SettingsSectionShell {title} {description}>
    <span>body</span>
  </SettingsSectionShell>
{/if}
