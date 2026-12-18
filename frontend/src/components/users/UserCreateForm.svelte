<script>
  import { t } from '$stores/locale';
  import { AUTH_TYPES } from '$lib/api/invitations';
  import UserFormPanel from './UserFormPanel.svelte';

  /**
   * Called with the entered values when the form is submitted.
   * @type {(values: {username: string, email: string, password: string, role: string, authType: import("$lib/api/invitations").AuthType, needsPassword: boolean}) => void}
   */
  export let onCreate = () => {};
  /** The viewer may mint admin and super_admin accounts. */
  export let canElevate = false;
  /** @type {Record<string, string>} */
  export let authTypeLabels = {};
  /** Server-owned minimum password length. */
  export let passwordMinLength = 12;

  let newUsername = '';
  let newEmail = '';
  let newPassword = '';
  let newRole = 'user';

  /**
   * Identity source for a directly-created account. Without this every
   * admin-created user was `local`, which on a deployment that has turned local
   * passwords off produces an account that can never sign in.
   * @type {import('$lib/api/invitations').AuthType}
   */
  let newAuthType = 'local';

  // Only a local account holds a password; the server rejects one on any other
  // auth_type rather than storing a credential it will never accept.
  $: createNeedsPassword = newAuthType === 'local';

  function submit() {
    onCreate({
      username: newUsername,
      email: newEmail,
      password: newPassword,
      role: newRole,
      authType: newAuthType,
      needsPassword: createNeedsPassword,
    });
  }
</script>

<UserFormPanel title={$t('userManagement.addNewUser')}>
  <div class="form-group">
    <label for="username">{$t('userManagement.fullName')}</label>
    <input
      type="text"
      id="username"
      bind:value={newUsername}
      placeholder={$t('userManagement.fullName')}
      required
    />
  </div>

  <div class="form-group">
    <label for="email">{$t('userManagement.email')}</label>
    <input
      type="email"
      id="email"
      bind:value={newEmail}
      placeholder={$t('userManagement.email')}
      required
    />
  </div>

  <div class="form-group">
    <label for="auth-type">{$t('userManagement.authType')}</label>
    <select id="auth-type" bind:value={newAuthType}>
      {#each AUTH_TYPES as authType (authType)}
        <option value={authType}>{authTypeLabels[authType] || authType}</option>
      {/each}
    </select>
    <span class="form-hint">{$t('userManagement.authTypeHint')}</span>
  </div>

  {#if createNeedsPassword}
    <!-- Only a local account holds a password. Sending one for ldap/oidc/
         pki is a 422, not a silent no-op — the field is hidden rather than
         disabled so nothing stale is submitted. -->
    <div class="form-group">
      <label for="password">{$t('common.password')}</label>
      <input
        type="password"
        id="password"
        bind:value={newPassword}
        placeholder={$t('common.password')}
        minlength={passwordMinLength}
        required
      />
      <span class="form-hint">
        {$t('userManagement.minimumCharacters', { min: passwordMinLength })}
      </span>
    </div>
  {:else}
    <p class="form-hint external-note">{$t('userManagement.externalAccountNote')}</p>
  {/if}

  <div class="form-group">
    <label for="role">{$t('userManagement.role')}</label>
    <select id="role" bind:value={newRole}>
      <option value="user">{$t('userManagement.roleUser')}</option>
      {#if canElevate}
        <!-- Only a super_admin may mint elevated accounts (backend enforces this) -->
        <option value="admin">{$t('userManagement.roleAdmin')}</option>
        <option value="super_admin">{$t('userManagement.roleSuperAdmin')}</option>
      {/if}
    </select>
    {#if canElevate && newRole === 'super_admin'}
      <span class="role-warning">{$t('userManagement.superAdminWarning')}</span>
    {/if}
  </div>

  <button on:click={submit} class="create-button" title={$t('userManagement.createUserTitle')}>
    {$t('userManagement.createUser')}
  </button>
</UserFormPanel>
