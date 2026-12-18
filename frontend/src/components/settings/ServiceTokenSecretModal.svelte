<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import CopyButton from '$components/ui/CopyButton.svelte';
  import { t } from '$stores/app/locale';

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
    <div class="token-warning" role="alert">{$t('settings.serviceTokens.createdWarning')}</div>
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

  .curl-label {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    margin: 0 0 var(--space-2);
  }


  .token-reveal code {
    direction: ltr;
    text-align: start;
  }
</style>
