<script lang="ts">
  export let shared = false;
</script>

<div class="section-header" class:shared-section-header={shared}>
  <h4>
    <slot name="icon" />
    <slot name="title" />
  </h4>
  <slot />
</div>

<style>
  .section-header h4 {
    font-size: var(--settings-card-title-size);
  }

  .shared-section-header h4 {
    color: var(--primary-on-surface);
  }

  @media (max-width: 768px) {
    .section-header {
      flex-direction: column;
      align-items: stretch;
      gap: var(--space-4);
    }
  }
</style>
