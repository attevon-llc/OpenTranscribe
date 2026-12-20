<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';
  import Spinner from '$components/ui/Spinner.svelte';

  export let oidcEnabled = false;
  export let pkiEnabled = false;
  export let oidcLoading = false;
  export let pkiLoading = false;
  /** The credential form is submitting; both buttons wait. */
  export let loading = false;
  /** Show the "or continue with" rule above the buttons (a credential form sits above them). */
  export let withDivider = false;

  const dispatch = createEventDispatcher<{ oidc: void; pki: void }>();
</script>

{#if withDivider}
  <div class="auth-divider">
    <span>{$t('auth.orContinueWith')}</span>
  </div>
{/if}

<div class="external-auth-buttons">
  {#if oidcEnabled}
    <button
      type="button"
      class="btn btn-secondary external-auth-button oidc-button"
      on:click={() => dispatch('oidc')}
      disabled={oidcLoading || loading}
    >
      {#if oidcLoading}
        <Spinner size="small" color="white" />
      {:else}
        <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <path
            d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-1 17.93c-3.95-.49-7-3.85-7-7.93 0-.62.08-1.21.21-1.79L9 15v1c0 1.1.9 2 2 2v1.93zm6.9-2.54c-.26-.81-1-1.39-1.9-1.39h-1v-3c0-.55-.45-1-1-1H8v-2h2c.55 0 1-.45 1-1V7h2c1.1 0 2-.9 2-2v-.41c2.93 1.19 5 4.06 5 7.41 0 2.08-.8 3.97-2.1 5.39z"
          />
        </svg>
      {/if}
      <span>{$t('auth.loginWithOidc')}</span>
    </button>
  {/if}

  {#if pkiEnabled}
    <button
      type="button"
      class="btn btn-secondary external-auth-button pki-button"
      on:click={() => dispatch('pki')}
      disabled={pkiLoading || loading}
    >
      {#if pkiLoading}
        <Spinner size="small" color="white" />
      {:else}
        <svg
          width="20"
          height="20"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
          <circle cx="12" cy="16" r="1" />
          <path d="M7 11V7a5 5 0 0 1 10 0v4" />
        </svg>
      {/if}
      <span>{$t('auth.loginWithCertificate')}</span>
    </button>
  {/if}
</div>

<style>
  /* Divider for external auth */
  .auth-divider {
    display: flex;
    align-items: center;
    margin: var(--space-6) 0;
  }

  .auth-divider::before,
  .auth-divider::after {
    content: '';
    flex: 1;
    height: 1px;
    background-color: var(--border-color);
  }

  .auth-divider span {
    padding: 0 var(--space-4);
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    white-space: nowrap;
  }

  .external-auth-buttons {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .external-auth-button {
    justify-content: center;
    gap: var(--space-3);
    width: 100%;
    padding: var(--space-3) var(--space-4);
    font-size: var(--font-size-ui);
  }

  .external-auth-button svg {
    flex-shrink: 0;
  }

  .oidc-button {
    border-color: var(--control-border);
  }

  .oidc-button:hover:not(:disabled) {
    border-color: var(--text-secondary);
    background-color: var(--button-hover);
  }

  .pki-button {
    border-color: var(--success-solid);
  }

  .pki-button:hover:not(:disabled) {
    border-color: var(--success-color);
    background-color: rgba(var(--success-color-rgb), 0.05);
  }

  .pki-button svg {
    color: var(--success-text);
  }
</style>
