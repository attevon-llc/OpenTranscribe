<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { resolve } from '$app/paths';
  import { goto } from '$app/navigation';
  import { changeOwnPassword, logout } from '$stores/auth/auth';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import { forcedChangeError } from '$lib/auth/loginIdentifier';
  import type { PasswordRequirement } from '$lib/auth/passwordPolicy';
  import FormField from '$components/ui/FormField.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import AuthLifecycleShell from '$components/auth/AuthLifecycleShell.svelte';
  import AuthPanelActions from '$components/auth/AuthPanelActions.svelte';
  import AuthLinkButton from '$components/auth/AuthLinkButton.svelte';

  /** Server-owned prose for the hold; falls back to the generic description. */
  export let message = '';
  export let requirements: PasswordRequirement[] = [];

  const dispatch = createEventDispatcher<{ abandon: void }>();

  let currentPassword = '';
  let newPassword = '';
  let confirmPassword = '';
  let loading = false;

  /**
   * Clear `must_change_password` via the one route that still answers.
   *
   * On success the flag is cleared server-side, the lifecycle hold drops, and
   * the next request goes through, so we proceed exactly as after a login.
   */
  async function submit() {
    const invalid = forcedChangeError(currentPassword, newPassword, confirmPassword);
    if (invalid) {
      toastStore.error($t(invalid));
      return;
    }

    loading = true;
    const result = await changeOwnPassword(currentPassword, newPassword);
    loading = false;

    if (!result.success) {
      toastStore.error(result.message || $t('auth.forcedChange.failed'));
      return;
    }

    currentPassword = '';
    newPassword = '';
    confirmPassword = '';
    toastStore.success($t('auth.forcedChange.success'));
    // Navigate immediately rather than through the usual "signing in"
    // flourish: the hold has already dropped, so the shell would render its
    // redirect placeholder over this page for the whole delay.
    void goto(resolve('/'), { replace: true });
  }

  /** Abandon the forced change: end the session and return to the sign-in form. */
  async function abandon() {
    currentPassword = '';
    newPassword = '';
    confirmPassword = '';
    dispatch('abandon');
    await logout();
  }
</script>

<AuthLifecycleShell
  title={$t('auth.forcedChange.title')}
  message={message || $t('auth.forcedChange.description')}
>
  <form on:submit|preventDefault={submit} class="auth-form">
    <FormField
      id="forced-current-password"
      label={$t('auth.forcedChange.currentPassword')}
      size="lg"
    >
      <input
        type="password"
        id="forced-current-password"
        bind:value={currentPassword}
        autocomplete="current-password"
        disabled={loading}
      />
    </FormField>

    <FormField id="forced-new-password" label={$t('auth.newPassword')} size="lg">
      <input
        type="password"
        id="forced-new-password"
        bind:value={newPassword}
        placeholder={$t('auth.newPasswordPlaceholder')}
        autocomplete="new-password"
        disabled={loading}
      />
    </FormField>

    <FormField id="forced-confirm-password" label={$t('auth.confirmPassword')} size="lg">
      <input
        type="password"
        id="forced-confirm-password"
        bind:value={confirmPassword}
        placeholder={$t('auth.confirmPasswordPlaceholder')}
        autocomplete="new-password"
        disabled={loading}
      />
    </FormField>

    <div class="password-policy">
      <strong>{$t('auth.passwordRequirements')}</strong>
      <ul>
        {#each requirements as req (req.key)}
          <li>{$t(req.key, req.params)}</li>
        {/each}
      </ul>
    </div>

    <button type="submit" class="btn btn-lg btn-primary" disabled={loading}>
      {#if loading}
        <Spinner size="small" color="white" /> {$t('auth.forcedChange.submitting')}
      {:else}
        {$t('auth.forcedChange.submit')}
      {/if}
    </button>
  </form>

  <AuthPanelActions>
    <AuthLinkButton cancel on:click={abandon} disabled={loading}>{$t('nav.logout')}</AuthLinkButton>
  </AuthPanelActions>
</AuthLifecycleShell>

<style>
  .password-policy {
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background-color: var(--background-color);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }

  .password-policy ul {
    margin: var(--space-2) 0 0;
    padding-inline-start: var(--space-4);
  }

  .password-policy li {
    margin-bottom: var(--space-1);
  }
</style>
