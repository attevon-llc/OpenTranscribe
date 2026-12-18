<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { resendEmailVerification } from '$lib/api/invitations';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import FormField from '$components/ui/FormField.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import AuthLifecycleShell from '$components/auth/AuthLifecycleShell.svelte';
  import AuthHint from '$components/auth/AuthHint.svelte';
  import AuthPanelActions from '$components/auth/AuthPanelActions.svelte';
  import AuthLinkButton from '$components/auth/AuthLinkButton.svelte';

  /** The address typed on the credential form; edited here and handed back to it. */
  export let email = '';

  const dispatch = createEventDispatcher<{ dismiss: void }>();

  let resendPending = false;
  let resendNotice = '';

  /**
   * Ask for a fresh verification link.
   *
   * The endpoint always answers 200 with ONE constant message (for a registered address, an
   * unknown one, and an already-verified one alike) and that message is rendered verbatim.
   * Branching on the outcome (or reporting "no such account") would rebuild the
   * account-existence oracle the endpoint exists to remove, and it needs no session to query.
   */
  async function resend() {
    const address = email.trim();
    if (!address) {
      toastStore.error($t('auth.emailRequired'));
      document.getElementById('verify-email-address')?.focus();
      return;
    }

    resendPending = true;
    try {
      const { message } = await resendEmailVerification(address);
      resendNotice = message || $t('auth.verifyEmail.resendSent');
    } catch {
      // Transport/rate-limit failure: a condition of the request, not of the address, so this
      // text must not vary with who was typed in.
      resendNotice = $t('auth.verifyEmail.resendUnavailable');
    } finally {
      resendPending = false;
    }
  }
</script>

<!-- Credentials accepted, address unverified. Distinct from a credential failure: there is
   nothing to retype, so offer the resend instead. -->
<AuthLifecycleShell
  title={$t('auth.verifyEmail.notVerifiedTitle')}
  message={$t('auth.verifyEmail.notVerifiedDescription')}
>
  <form on:submit|preventDefault={resend} class="auth-form">
    <FormField id="verify-email-address" label={$t('auth.email')} size="lg">
      <input
        type="email"
        id="verify-email-address"
        bind:value={email}
        placeholder={$t('auth.emailPlaceholder')}
        autocomplete="email"
        disabled={resendPending}
      />
    </FormField>

    <button type="submit" class="btn btn-lg btn-primary" disabled={resendPending}>
      {#if resendPending}
        <Spinner size="small" color="white" /> {$t('auth.verifyEmail.resending')}
      {:else}
        {$t('auth.verifyEmail.resend')}
      {/if}
    </button>
  </form>

  {#if resendNotice}
    <!-- Rendered verbatim and identically for every address: this notice must never imply
       whether the account exists. -->
    <AuthHint role="status" aria-live="polite">{resendNotice}</AuthHint>
  {/if}

  <AuthPanelActions>
    <AuthLinkButton cancel on:click={() => dispatch('dismiss')}>
      {$t('auth.backToLogin')}
    </AuthLinkButton>
  </AuthPanelActions>
</AuthLifecycleShell>
