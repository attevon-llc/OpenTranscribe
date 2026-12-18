<script>
  import { t, locale } from '$stores/locale';
  import { formatDateTime } from '$lib/utils/formatting';

  /** @type {import('$lib/users/userTypes').TableUser} */
  export let currentUser;
  /** The signed-in viewer's uuid: a row never offers actions on itself. */
  export let currentUserId = null;
  /** UUID of the row with an account action in flight; its buttons are disabled. */
  export let pendingUuid = null;
  /** The per-row mutations from `createAccountActions`. */
  export let accountActions;
  /** @type {(uuid: string) => void} */
  export let onUserRecovery = () => {};
  /** @type {(user: import('$lib/users/userTypes').TableUser) => void} */
  export let onResetPassword = () => {};
  /** @type {(user: import('$lib/users/userTypes').TableUser) => void} */
  export let onLinkIdentity = () => {};
  /** UUID of the row whose expiration-date editor is open, or null. */
  export let expirationEditUuid = null;
  /** Value bound to the open row's `<input type="date">`. */
  export let expirationEditValue = '';
  /** @type {(user: import('$lib/users/userTypes').TableUser) => void} */
  export let onOpenExpiration = () => {};
  export let onCloseExpiration = () => {};
  /** @type {(user: import('$lib/users/userTypes').TableUser) => void} */
  export let onSaveExpiration = () => {};

  // What this viewer may do on this row: the server's allowed_actions.
  $: can = new Set(currentUser.allowed_actions ?? []);
</script>

<div class="table-actions">
  {#if currentUser.uuid !== currentUserId}
    {#if can.has('toggle_local_fallback')}
      <button
        class="icon-button fallback-toggle-button"
        class:active={currentUser.allow_local_fallback}
        on:click={() => accountActions.toggleLocalFallback(currentUser)}
        title={currentUser.allow_local_fallback
          ? $t('userManagement.disableLocalFallback', {
              name: currentUser.full_name || currentUser.email,
            })
          : $t('userManagement.enableLocalFallback', {
              name: currentUser.full_name || currentUser.email,
            })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4" />
          <polyline points="10 17 15 12 10 7" />
          <line x1="15" y1="12" x2="3" y2="12" />
        </svg>
      </button>
    {/if}
    {#if can.has('reset_password')}
      <button
        class="icon-button reset-password-button"
        on:click={() => onResetPassword(currentUser)}
        title={$t('userManagement.resetPasswordFor', {
          name: currentUser.full_name || currentUser.email,
        })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <rect width="18" height="11" x="3" y="11" rx="2" ry="2" />
          <path d="M7 11V7a5 5 0 0 1 10 0v4" />
        </svg>
      </button>
    {/if}<!-- end reset-password button -->
    {#if can.has('lock')}
      <button
        class="icon-button lock-button"
        disabled={pendingUuid === currentUser.uuid}
        on:click={() => accountActions.lockAccount(currentUser)}
        title={$t('userManagement.lockAccountFor', {
          name: currentUser.full_name || currentUser.email,
        })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <rect width="18" height="11" x="3" y="11" rx="2" ry="2" />
          <path d="M7 11V7a5 5 0 0 1 10 0v4" />
          <line x1="12" x2="12" y1="15" y2="18" />
        </svg>
      </button>
    {/if}
    <!-- Clears a failed-login lockout. Deliberately NOT paired with
               the lock button: the endpoint resets the lockout counter and
               does not re-activate a deactivated account. -->
    <button
      class="icon-button unlock-button"
      disabled={pendingUuid === currentUser.uuid}
      on:click={() => accountActions.unlockAccount(currentUser)}
      title={$t('userManagement.unlockAccountFor', {
        name: currentUser.full_name || currentUser.email,
      })}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <rect width="18" height="11" x="3" y="11" rx="2" ry="2" />
        <path d="M7 11V7a5 5 0 0 1 9.9-1" />
      </svg>
    </button>
    {#if can.has('force_logout')}
      <button
        class="icon-button force-logout-button"
        disabled={pendingUuid === currentUser.uuid}
        on:click={() => accountActions.forceLogout(currentUser)}
        title={$t('userManagement.forceLogoutFor', {
          name: currentUser.full_name || currentUser.email,
        })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
          <polyline points="16 17 21 12 16 7" />
          <line x1="21" y1="12" x2="9" y2="12" />
        </svg>
      </button>
    {/if}
    {#if can.has('reset_mfa')}
      <button
        class="icon-button mfa-reset-button"
        disabled={pendingUuid === currentUser.uuid}
        on:click={() => accountActions.resetUserMFA(currentUser)}
        title={$t('userManagement.resetMfaFor', {
          name: currentUser.full_name || currentUser.email,
        })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M20 13c0 5-3.5 7.5-8 9-4.5-1.5-8-4-8-9V6l8-3 8 3Z" />
          <line x1="9.5" y1="9.5" x2="14.5" y2="14.5" />
          <line x1="14.5" y1="9.5" x2="9.5" y2="14.5" />
        </svg>
      </button>
    {/if}
    {#if can.has('link_identity')}
      <!-- The account_linking operator remedy (P1.3): sets the
               provider's own identifier so a login that a source
               like Authentik (hardcodes email_verified: false)
               cannot link by email matches directly instead. Hidden
               entirely for a super_admin target — the backend
               refuses it unconditionally, that account is
               local-only by design. -->
      <button
        class="icon-button link-identity-button"
        disabled={pendingUuid === currentUser.uuid}
        on:click={() => onLinkIdentity(currentUser)}
        title={$t('userManagement.linkIdentityFor', {
          name: currentUser.full_name || currentUser.email,
        })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />
          <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />
        </svg>
      </button>
    {/if}
    {#if !can.has('edit_expiration')}
      <!-- No expiration editor: PUT /users/{uuid} refuses this target. -->
    {:else if expirationEditUuid === currentUser.uuid}
      <span class="expiration-editor">
        <input
          type="date"
          bind:value={expirationEditValue}
          aria-label={$t('userManagement.setExpirationFor', {
            name: currentUser.full_name || currentUser.email,
          })}
        />
        <button
          class="icon-button expiration-save-button"
          disabled={pendingUuid === currentUser.uuid}
          on:click={() => onSaveExpiration(currentUser)}
          title={$t('common.save')}
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <polyline points="20 6 9 17 4 12" />
          </svg>
        </button>
        <button
          class="icon-button expiration-cancel-button"
          disabled={pendingUuid === currentUser.uuid}
          on:click={onCloseExpiration}
          title={$t('common.cancel')}
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <line x1="18" x2="6" y1="6" y2="18" />
            <line x1="6" x2="18" y1="6" y2="18" />
          </svg>
        </button>
      </span>
    {:else}
      <button
        class="icon-button expiration-button"
        class:active={currentUser.account_expires_at}
        on:click={() => onOpenExpiration(currentUser)}
        title={currentUser.account_expires_at
          ? $t('userManagement.editExpirationFor', {
              name: currentUser.full_name || currentUser.email,
              date: formatDateTime(
                currentUser.account_expires_at,
                $t('userManagement.notAvailable'),
                $locale
              ),
            })
          : $t('userManagement.setExpirationFor', {
              name: currentUser.full_name || currentUser.email,
            })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <rect width="18" height="18" x="3" y="4" rx="2" ry="2" />
          <line x1="16" x2="16" y1="2" y2="6" />
          <line x1="8" x2="8" y1="2" y2="6" />
          <line x1="3" x2="21" y1="10" y2="10" />
        </svg>
      </button>
    {/if}
    <button
      class="icon-button recover-button"
      on:click={() => onUserRecovery(currentUser.uuid)}
      title={$t('userManagement.recoverFilesFor', {
        name: currentUser.full_name || currentUser.email,
      })}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
        <path d="M3 3v5h5" />
        <path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16" />
        <path d="M16 16h5v5" />
      </svg>
    </button>
    {#if can.has('delete')}
      <button
        class="icon-button delete-button"
        on:click={() => accountActions.deleteUser(currentUser.uuid)}
        title={$t('userManagement.deleteAccount', {
          name: currentUser.full_name || currentUser.email,
        })}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M3 6h18" />
          <path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6" />
          <path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2" />
          <line x1="10" x2="10" y1="11" y2="17" />
          <line x1="14" x2="14" y1="11" y2="17" />
        </svg>
      </button>
    {/if}
  {:else}
    <span class="self-user">{$t('userManagement.currentUser')}</span>
  {/if}
</div>

<style>
  /* Recover button - green */
  .recover-button {
    background-color: var(--success-bg);
    color: var(--success-text);
  }

  .recover-button:hover:not(:disabled) {
    background-color: var(--success-solid);
    color: var(--text-on-solid);
    transform: scale(1.05);
  }

  .recover-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  /* Fallback toggle button - amber/orange */
  .fallback-toggle-button {
    background-color: var(--warning-bg);
    color: var(--warning-text);
  }

  .fallback-toggle-button:hover:not(:disabled) {
    background-color: var(--warning-solid);
    color: var(--text-on-warning);
    transform: scale(1.05);
  }

  .fallback-toggle-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  .fallback-toggle-button.active {
    background-color: var(--warning-solid);
    color: var(--text-on-warning);
  }

  .fallback-toggle-button.active:hover:not(:disabled) {
    background-color: var(--warning-solid-hover);
  }

  /* Expiration button - blue */
  .expiration-button {
    background-color: rgba(var(--accent-rgb), 0.1);
    color: var(--primary-on-surface);
  }

  .expiration-button:hover:not(:disabled) {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    transform: scale(1.05);
  }

  .expiration-button.active {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
  }

  .expiration-button.active:hover:not(:disabled) {
    background-color: var(--primary-color);
  }

  .expiration-editor {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .expiration-editor input[type='date'] {
    height: 32px;
    padding: 0 var(--space-1-5);
  }

  .expiration-save-button {
    background-color: var(--success-bg);
    color: var(--success-text);
  }

  .expiration-save-button:hover:not(:disabled) {
    background-color: var(--success-solid);
    color: var(--text-on-solid);
  }

  .expiration-cancel-button {
    background-color: var(--button-hover);
    color: var(--text-secondary);
  }

  .expiration-cancel-button:hover:not(:disabled) {
    background-color: var(--button-secondary-bg-hover);
    color: var(--text-color);
  }

  /* Reset password button - brand blue */
  .reset-password-button {
    background-color: rgba(var(--primary-color-rgb), 0.1);
    color: var(--primary-on-surface);
  }

  .reset-password-button:hover:not(:disabled) {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    transform: scale(1.05);
  }

  .reset-password-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  /* Lock account - orange */
  .lock-button {
    background-color: var(--warning-bg);
    color: var(--warning-text);
  }

  .lock-button:hover:not(:disabled) {
    background-color: var(--warning-solid);
    color: var(--text-on-warning);
    transform: scale(1.05);
  }

  .lock-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  /* Clear login lockout - sky */
  .unlock-button {
    background-color: var(--info-bg);
    color: var(--info-text);
  }

  .unlock-button:hover:not(:disabled) {
    background-color: var(--info-solid);
    color: var(--text-on-solid);
    transform: scale(1.05);
  }

  .unlock-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  /* Force logout - slate */
  .force-logout-button {
    background-color: var(--button-hover);
    color: var(--text-on-tint);
  }

  .force-logout-button:hover:not(:disabled) {
    background-color: var(--button-secondary-bg-hover);
    color: var(--text-color);
    transform: scale(1.05);
  }

  .force-logout-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  /* MFA reset - teal */
  .mfa-reset-button {
    background-color: var(--info-bg);
    color: var(--info-text);
  }

  .mfa-reset-button:hover:not(:disabled) {
    background-color: var(--info-solid);
    color: var(--text-on-solid);
    transform: scale(1.05);
  }

  .mfa-reset-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  /* Link external identity - teal */
  .link-identity-button {
    background-color: var(--info-bg);
    color: var(--info-text);
  }

  .link-identity-button:hover:not(:disabled) {
    background-color: var(--info-solid);
    color: var(--text-on-solid);
    transform: scale(1.05);
  }

  .link-identity-button:active:not(:disabled) {
    transform: scale(0.95);
  }

  .self-user {
    font-style: italic;
    color: var(--text-secondary);
    font-size: var(--settings-help-size);
  }
</style>
