<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { verifyMFA } from '$stores/auth/auth';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import { focusOnMount } from '$lib/actions/focusOnMount';
  import FormField from '$components/ui/FormField.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import AuthPanelActions from '$components/auth/AuthPanelActions.svelte';
  import AuthLinkButton from '$components/auth/AuthLinkButton.svelte';

  /** Short-lived half-token from the login step; memory only. */
  export let mfaToken: string;

  const dispatch = createEventDispatcher<{ success: void; cancel: void }>();

  let mfaCode = '';
  let useBackupCode = false;
  let loading = false;

  async function submit() {
    if (!mfaCode.trim()) {
      toastStore.error($t('auth.mfaCodeRequired'));
      return;
    }

    loading = true;

    try {
      const result = await verifyMFA(mfaToken, mfaCode.trim(), useBackupCode);

      if (result.success) {
        dispatch('success');
      } else {
        toastStore.error(result.message || $t('auth.mfaVerificationFailed'));
        mfaCode = '';
      }
    } catch (err) {
      console.error('MFA verification error:', err);
      toastStore.error($t('auth.unexpectedError'));
      mfaCode = '';
    } finally {
      loading = false;
    }
  }
</script>

<div class="mfa-form">
  <div class="mfa-icon">
    <svg
      width="48"
      height="48"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
    >
      <rect x="3" y="11" width="18" height="11" rx="2" ry="2" />
      <path d="M7 11V7a5 5 0 0 1 10 0v4" />
      <circle cx="12" cy="16" r="1" />
    </svg>
  </div>
  <h2>{$t('auth.mfaRequired')}</h2>
  <p class="mfa-description">
    {#if useBackupCode}
      {$t('auth.mfaEnterBackupCode')}
    {:else}
      {$t('auth.mfaEnterCode')}
    {/if}
  </p>

  <form on:submit|preventDefault={submit} class="auth-form">
    <FormField
      id="mfaCode"
      label={useBackupCode ? $t('auth.backupCode') : $t('auth.mfaCode')}
      size="lg"
    >
      <input
        type="text"
        id="mfaCode"
        bind:value={mfaCode}
        placeholder={useBackupCode ? 'XXXX-XXXX' : '000000'}
        autocomplete="one-time-code"
        inputmode={useBackupCode ? 'text' : 'numeric'}
        pattern={useBackupCode ? '[A-Za-z0-9]{4}-[A-Za-z0-9]{4}' : '[0-9]{6}'}
        maxlength={useBackupCode ? 9 : 6}
        use:focusOnMount
      />
    </FormField>

    <button type="submit" class="btn btn-lg btn-primary" disabled={loading}>
      {#if loading}
        <Spinner size="small" color="white" /> {$t('auth.verifying')}
      {:else}
        {$t('auth.mfaVerify')}
      {/if}
    </button>
  </form>

  <AuthPanelActions>
    <AuthLinkButton on:click={() => (useBackupCode = !useBackupCode)}>
      {#if useBackupCode}
        {$t('auth.useAuthenticatorApp')}
      {:else}
        {$t('auth.useBackupCode')}
      {/if}
    </AuthLinkButton>
    <AuthLinkButton cancel on:click={() => dispatch('cancel')}>{$t('auth.cancel')}</AuthLinkButton>
  </AuthPanelActions>
</div>

<style>
  .mfa-form {
    text-align: center;
  }

  .mfa-icon {
    margin-bottom: var(--space-4);
    color: var(--primary-on-surface);
  }

  .mfa-form h2 {
    font-size: var(--font-size-xl);
    color: var(--text-color);
    margin-bottom: var(--space-2);
  }

  .mfa-description {
    color: var(--text-secondary);
    font-size: var(--font-size-body);
    margin-bottom: var(--space-6);
  }

  .mfa-form :global(.form-field) {
    text-align: start;
  }

  .mfa-form input {
    text-align: center;
    font-size: var(--font-size-xl);
    letter-spacing: 0.25em;
    font-family: monospace;
  }
</style>
