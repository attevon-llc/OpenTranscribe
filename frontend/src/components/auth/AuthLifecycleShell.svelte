<script lang="ts">
  import AuthHint from '$components/auth/AuthHint.svelte';
  /** Frame of an account-lifecycle / email-verification panel: heading, message, optional hint. */
  export let title: string;
  export let message: string;
  export let hint = '';
</script>

<div class="lifecycle-panel">
  <h2>{title}</h2>
  <p class="lifecycle-message">{message}</p>
  {#if hint}<AuthHint>{hint}</AuthHint>{/if}
  <slot />
</div>

<style>
  .lifecycle-panel h2 {
    font-size: var(--font-size-xl);
    color: var(--text-color);
    margin-bottom: var(--space-2);
    text-align: center;
  }

  .lifecycle-message {
    color: var(--text-secondary);
    font-size: var(--font-size-body);
    margin-bottom: var(--space-6);
    text-align: center;
  }
</style>
