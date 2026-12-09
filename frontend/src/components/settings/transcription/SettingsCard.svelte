<!--
  SettingsCard.svelte - the one settings card: title (+ optional InfoTip), one description line,
  content. Self-styled from the settings scale tokens (theme.css, "Settings scale") so it looks
  the same in every panel, with or without a `.tx-form` ancestor. The title is an h4: the
  section heading above it in the modal is the h3.
-->
<script lang="ts">
  import InfoTip from './InfoTip.svelte';

  export let title: string;
  export let description = '';
  export let tooltip = '';
</script>

<div class="settings-section settings-card">
  <div class="title-row">
    <h4 class="settings-card-title">{title}</h4>
    {#if tooltip}
      <InfoTip>{tooltip}</InfoTip>
    {/if}
  </div>
  {#if description}
    <p class="section-desc">{description}</p>
  {/if}
  <slot />
</div>

<style>
  .settings-card {
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    padding: var(--settings-card-padding);
  }

  .title-row {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .title-row:not(:has(+ .section-desc)) {
    margin-block-end: var(--space-2);
  }

  .settings-card-title {
    margin: 0;
    font-size: var(--settings-card-title-size);
    font-weight: var(--font-weight-semibold);
    line-height: var(--line-height-tight);
    color: var(--text-color);
  }

  .section-desc {
    margin: var(--space-1) 0 var(--settings-stack-gap);
    font-size: var(--settings-help-size);
    line-height: var(--line-height-snug);
    color: var(--text-secondary);
  }
</style>
