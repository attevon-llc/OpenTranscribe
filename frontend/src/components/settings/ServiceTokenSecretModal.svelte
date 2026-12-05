<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import CopyButton from '$components/ui/CopyButton.svelte';
  import { t } from '$stores/locale';

  /**
   * Shows a freshly issued service token exactly once. The parent owns the value and
   * nulls it on `close`; nothing here stores, logs or re-fetches it.
   */
  export let token: string | null = null;
  export let onClose: () => void;

  $: curl = token
    ? `curl -H "Authorization: Bearer ${token}" ${window.location.origin}/api/files`
    : '';
</script>

<BaseModal
  isOpen={token !== null}
  title={$t('settings.serviceTokens.createdTitle')}
  size="md"
  {onClose}
>
  {#if token}
    <div class="warning-box" role="alert">{$t('settings.serviceTokens.createdWarning')}</div>
    <div class="token-reveal" data-testid="service-token-secret">
      <code>{token}</code>
      <CopyButton text={token} />
    </div>
    <p class="curl-label">{$t('settings.serviceTokens.curlExample')}</p>
    <div class="token-reveal">
      <code dir="ltr">{curl}</code>
      <CopyButton text={curl} iconOnly />
    </div>
  {/if}
  <svelte:fragment slot="footer">
    <button type="button" class="btn btn-primary" on:click={onClose}>
      {$t('common.close')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .warning-box {
    background: var(--color-warning-bg);
    border: 1px solid var(--color-warning-border);
    border-radius: var(--radius-md);
    padding: var(--space-3);
    font-size: var(--font-size-sm);
    margin-bottom: var(--space-4);
  }

  .curl-label {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    margin: 0 0 var(--space-2);
  }

  .token-reveal {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    background: var(--color-bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-2-5);
    margin-bottom: var(--space-4);
  }

  .token-reveal code {
    flex: 1;
    font-family: var(--font-mono);
    font-size: var(--font-size-xs);
    word-break: break-all;
    direction: ltr;
    text-align: start;
  }
</style>
