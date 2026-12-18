<!--
  ProfileWithdrawDialog.svelte — withdraw a speaker profile's consent (the same shape as granting it).

  Withdrawing deletes the voiceprints made for this profile (its embedding, the voiceprints of the
  speakers linked to it, identities the voiceprints made); the profile, its name and avatar stay.
  So it asks once: a ticked box AND the typed word `WITHDRAW`, then follows the purge to the end
  and shows what each store lost. 503 means the withdrawal is saved but the deletion could not be
  queued; repeating the request is safe and queues it.
-->
<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import PurgeProgress from '$components/privacy/PurgeProgress.svelte';
  import { PrivacyApi, WITHDRAW_CONFIRM_WORD } from '$lib/api/privacy';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { getErrorStatus } from '$lib/utils/apiError';
  import { resetEffectivePrivacy } from '$stores/privacy/privacyPolicy';
  import { t } from '$stores/app/locale';

  export let isOpen = false;
  export let profileUuid: string;
  export let profileName = '';
  export let onClose: () => void = () => {};
  /** Called once the withdrawal is accepted, so the panel re-reads the state. */
  export let onWithdrawn: () => void = () => {};

  let understood = false;
  let typed = '';
  let busy = false;
  let errorKey = '';
  let taskId = '';
  let wasOpen = false;

  // Every opening starts from a clean slate: a stale ticked box must never pre-arm a withdrawal.
  function syncOpen(open: boolean) {
    if (open === wasOpen) return;
    wasOpen = open;
    if (!open) return;
    understood = false;
    typed = '';
    busy = false;
    errorKey = '';
    taskId = '';
  }
  $: syncOpen(isOpen);

  $: canConfirm = understood && typed === WITHDRAW_CONFIRM_WORD && !busy && taskId === '';

  async function confirm() {
    if (!canConfirm) return;
    busy = true;
    errorKey = '';
    try {
      const accepted = await PrivacyApi.withdrawProfileConsent(profileUuid);
      resetEffectivePrivacy();
      taskId = accepted.purge_task_id;
      onWithdrawn();
    } catch (error) {
      console.error('Failed to withdraw the consent:', error);
      errorKey =
        getErrorStatus(error) === 503
          ? 'privacyData.withdraw.notQueued'
          : privacyDataErrorKey(error, 'privacyData.withdraw.error');
    } finally {
      busy = false;
    }
  }
</script>

<BaseModal
  {isOpen}
  {onClose}
  size="md"
  title={$t('privacyData.withdraw.title')}
  closeOnBackdropClick={false}
>
  <div class="withdraw" data-testid="withdraw-dialog">
    {#if taskId === ''}
      <p>{$t('privacyData.withdraw.lead', { name: profileName })}</p>
      <ul>
        <li>{$t('privacyData.withdraw.deletes')}</li>
      </ul>
      <p class="kept">{$t('privacyData.withdraw.kept')}</p>
      <label class="understand">
        <input type="checkbox" bind:checked={understood} disabled={busy} />
        <span>{$t('privacyData.withdraw.understand')}</span>
      </label>
      <label class="typed">
        <span>{$t('privacyData.withdraw.typeToConfirm', { word: WITHDRAW_CONFIRM_WORD })}</span>
        <input
          type="text"
          bind:value={typed}
          disabled={busy}
          autocomplete="off"
          spellcheck="false"
          dir="ltr"
        />
      </label>
      {#if errorKey}
        <p class="error" role="alert" data-testid="withdraw-error">{$t(errorKey)}</p>
      {/if}
    {:else}
      <PurgeProgress {taskId} />
    {/if}
  </div>

  <svelte:fragment slot="footer">
    <button class="btn btn-secondary" type="button" on:click={onClose}>
      {taskId === '' ? $t('common.cancel') : $t('common.close')}
    </button>
    {#if taskId === ''}
      <button
        class="btn btn-danger"
        type="button"
        data-testid="withdraw-confirm"
        disabled={!canConfirm}
        on:click={confirm}
      >
        {busy ? $t('privacyData.withdraw.working') : $t('privacyData.withdraw.confirm')}
      </button>
    {/if}
  </svelte:fragment>
</BaseModal>

<style>
  .withdraw {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    font-size: var(--font-size-md);
    color: var(--text-color);
  }

  p,
  ul {
    margin: 0;
    line-height: 1.5;
  }

  ul {
    padding-inline-start: var(--space-5);
  }

  .kept {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .understand {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
    cursor: pointer;
  }

  .typed {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-weight: var(--font-weight-medium);
  }

  .typed input {
    max-width: 14rem;
    font-family: monospace;
  }

  .error {
    color: var(--error-text);
  }
</style>
