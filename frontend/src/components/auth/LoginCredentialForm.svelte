<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import type { Readable } from 'svelte/store';
  import { resolve } from '$app/paths';
  import { t } from '$stores/locale';
  import EyeIcon from '$components/ui/EyeIcon.svelte';
  import FormField from '$components/ui/FormField.svelte';
  import Spinner from '$components/ui/Spinner.svelte';

  export let email = '';
  export let password = '';
  export let loading = false;
  /** Field errors; an empty string shows none. */
  export let emailError = '';
  export let passwordError = '';
  /** Self-service reset only exists for passwords stored here; an LDAP-only deployment has none. */
  export let showForgotPassword = false;
  /** Seconds left of a 429/503 Retry-After hold on the submit button. */
  export let retryRemaining: Readable<number>;

  const dispatch = createEventDispatcher<{ submit: void }>();

  let showPassword = false;
</script>

<form on:submit|preventDefault={() => dispatch('submit')} class="auth-form">
  <FormField
    id="email"
    label={$t('auth.emailOrUsername')}
    size="lg"
    error={emailError}
    let:describedby
    let:invalid
  >
    <input
      type="text"
      id="email"
      bind:value={email}
      placeholder={$t('auth.emailOrUsernamePlaceholder')}
      aria-describedby={describedby}
      aria-invalid={invalid}
      autocomplete="username"
    />
  </FormField>

  <FormField
    id="password"
    label={$t('common.password')}
    size="lg"
    error={passwordError}
    let:describedby
    let:invalid
  >
    <button
      slot="label-after"
      type="button"
      class="toggle-password"
      on:click={() => (showPassword = !showPassword)}
      aria-label={showPassword ? $t('auth.hidePassword') : $t('auth.showPassword')}
      title={showPassword ? $t('auth.hidePassword') : $t('auth.showPassword')}
    >
      <EyeIcon visible={showPassword} />
    </button>
    {#if showPassword}
      <input
        type="text"
        id="password"
        bind:value={password}
        placeholder={$t('auth.passwordPlaceholder')}
        aria-describedby={describedby}
        aria-invalid={invalid}
        autocomplete="current-password"
      />
    {:else}
      <input
        type="password"
        id="password"
        bind:value={password}
        placeholder={$t('auth.passwordPlaceholder')}
        aria-describedby={describedby}
        aria-invalid={invalid}
        autocomplete="current-password"
      />
    {/if}
  </FormField>

  {#if showForgotPassword}
    <div class="forgot-password-row">
      <a href={resolve('/forgot-password')} class="forgot-password-link">
        {$t('auth.forgotPassword')}
      </a>
    </div>
  {/if}

  <button type="submit" class="btn btn-lg btn-primary" disabled={loading || $retryRemaining > 0}>
    {#if loading}
      <Spinner size="small" color="white" /> {$t('auth.signingIn')}
    {:else if $retryRemaining > 0}
      {$t('auth.retryIn', { seconds: $retryRemaining })}
    {:else}
      {$t('auth.signIn')}
    {/if}
  </button>
</form>

<style>
  .forgot-password-row {
    text-align: end;
    margin-top: calc(-1 * var(--space-2));
  }

  .forgot-password-link {
    color: var(--text-secondary);
    font-size: var(--font-size-md);
    text-decoration: none;
  }

  .forgot-password-link:hover {
    color: var(--primary-on-surface);
    text-decoration: underline;
  }
</style>
