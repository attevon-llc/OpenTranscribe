<script lang="ts">
  /** Section heading; omitted by panels that draw their own. */
  export let title = '';
  export let description = '';
</script>

<div class="content-section">
  {#if title}
    {#if $$slots.tip}
      <div class="section-title-row">
        <h3 class="section-title">{title}</h3>
        <slot name="tip" />
      </div>
    {:else}
      <h3 class="section-title">{title}</h3>
    {/if}
  {/if}
  {#if description}
    <p class="section-description">{description}</p>
  {/if}
  <slot />
</div>

<style>
  .content-section {
    max-width: 100%;
  }

  .section-title {
    font-size: var(--settings-section-title-size);
    font-weight: var(--font-weight-semibold);
    line-height: var(--line-height-tight);
    margin: 0 0 var(--space-1) 0;
    color: var(--text-color);
  }

  .section-title-row {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin: 0 0 var(--space-1) 0;
  }

  .section-title-row .section-title {
    margin: 0;
  }

  .section-description {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    margin: 0 0 var(--space-5) 0;
  }
</style>
