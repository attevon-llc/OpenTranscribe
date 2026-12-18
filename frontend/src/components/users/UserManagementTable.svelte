<script>
  import { onDestroy, onMount } from 'svelte';
  import { createDebouncedHandler } from '$lib/utils/debounce';
  import axiosInstance from '$lib/axios';
  import { AdminApi } from '$lib/api/admin';
  import { user } from '$stores/auth/auth';
  import { toastStore } from '$stores/toast';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import LinkIdentityModal from './LinkIdentityModal.svelte';
  import PasswordResetModal from '$components/users/PasswordResetModal.svelte';
  import UserCreateForm from './UserCreateForm.svelte';
  import UserInviteForm from './UserInviteForm.svelte';
  import UserRow from './UserRow.svelte';
  import UserRowActions from './UserRowActions.svelte';
  import UserTableFrame from './UserTableFrame.svelte';
  import UsersLoading from './UsersLoading.svelte';
  import PendingInvitations from './PendingInvitations.svelte';
  import { t } from '$stores/locale';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    canAssignElevatedRoles,
    isSuperAdmin as viewerIsSuperAdmin,
  } from '$lib/users/rowPermissions';
  import { toDateInputValue } from '$lib/users/accountExpiry';
  import { createAccountActions } from '$lib/users/accountActions';
  import { createInvitationsController } from '$lib/users/invitationsController';

  /** @typedef {import('$lib/users/userTypes').TableUser} User */

  /** @type {Array<User>} */
  export let users = [];

  /** @type {boolean} */
  export let loading = false;

  /** @type {Function} */
  export let onRefresh = () => {};

  /** @type {Function} */
  export let onUserRecovery = () => {};

  /**
   * Asked for the accounts matching the search box; the server searches the whole directory.
   * @type {(query: string) => void}
   */
  export let onSearch = () => {};

  /** @type {boolean} */
  let showInviteForm = false;

  // Confirmation modal state
  const confirmDialog = createConfirmDialog();
  const {
    isOpen: confirmOpen,
    title: confirmTitle,
    message: confirmMessage,
    confirmText: confirmLabel,
  } = confirmDialog;

  const accountActions = createAccountActions(confirmDialog, () => onRefresh());
  /** UUID of the row with an account action in flight; its buttons are disabled. */
  const { pendingUuid: pendingActionUuid } = accountActions;

  const invites = createInvitationsController(confirmDialog);
  const {
    form: inviteForm,
    invitations,
    loading: invitationsLoading,
    submitting: inviteSubmitting,
    revokingUuid: pendingInviteUuid,
  } = invites;

  // Server-owned password policy (GET /auth/password-policy). Hardcoding a
  // client-side minimum drifts from the backend's — it said 8 while the policy
  // required 12, so every "valid" password bounced off the API.
  /** @type {number} */
  let passwordMinLength = 12;

  onMount(() => {
    void (async () => {
      try {
        const { data } = await axiosInstance.get('/auth/password-policy');
        if (typeof data?.min_length === 'number' && data.min_length > 0) {
          passwordMinLength = data.min_length;
        }
      } catch (err) {
        console.warn('Could not load password policy; using default minimum', err);
      }
      await invites.refresh();
    })();
  });

  // Reactive so a language switch re-renders the labels; a plain helper that
  // reads $t internally would not re-run on locale change.
  $: roleLabels = /** @type {Record<string, string>} */ ({
    user: $t('userManagement.roleUser'),
    admin: $t('userManagement.roleAdmin'),
    super_admin: $t('userManagement.roleSuperAdmin'),
  });

  $: authTypeLabels = /** @type {Record<string, string>} */ ({
    local: $t('userManagement.authTypeLocal'),
    ldap: $t('userManagement.authTypeLdap'),
    oidc: $t('userManagement.authTypeOidc'),
    pki: $t('userManagement.authTypePki'),
  });

  // The backend pre-computes `status` (pending|accepted|revoked|expired) — this
  // maps it to a label only. Never re-derive it from expires_at/used_at here.
  $: invitationStatusLabels = /** @type {Record<string, string>} */ ({
    pending: $t('userManagement.invitationStatusPending'),
    accepted: $t('userManagement.invitationStatusAccepted'),
    revoked: $t('userManagement.invitationStatusRevoked'),
    expired: $t('userManagement.invitationStatusExpired'),
  });

  /**
   * The account whose password-reset dialog is open, or null.
   * @type {User|null}
   */
  let passwordResetUser = null;

  /** @type {boolean} */
  let showAddUserForm = false;

  /** @type {string} */
  let searchTerm = '';

  const searchDebounce = createDebouncedHandler(() => onSearch(searchTerm.trim()), 300);
  onDestroy(searchDebounce.cleanup);

  $: currentUserId = $user ? $user.uuid : null;

  $: isSuperAdmin = viewerIsSuperAdmin($user);

  // Minting an admin or super_admin account, directly or by invitation, is
  // super_admin-only server-side.
  $: canElevate = canAssignElevatedRoles($user);

  /**
   * Create a new user from the add-user form's values.
   * @param {{username: string, email: string, password: string, role: string, authType: import('$lib/api/invitations').AuthType, needsPassword: boolean}} values
   */
  async function createUser(values) {
    if (!values.username || !values.email || (values.needsPassword && !values.password)) {
      toastStore.error($t('userManagement.fillAllFields'));
      return;
    }

    // A super_admin can change auth configuration and other users' roles —
    // confirm before minting one.
    if (values.role === 'super_admin') {
      confirmDialog.request(
        $t('userManagement.confirmSuperAdminTitle'),
        $t('userManagement.confirmSuperAdminCreate', { name: values.username || values.email }),
        () => executeCreateUser(values),
        { confirmText: $t('userManagement.confirmSuperAdminButton') }
      );
      return;
    }

    await executeCreateUser(values);
  }

  /**
   * Create the user after any confirmation step
   * @param {{username: string, email: string, password: string, role: string, authType: import('$lib/api/invitations').AuthType}} values
   */
  async function executeCreateUser(values) {
    try {
      // AdminApi.createUser omits `password` entirely for an external auth_type
      // (the backend 422s on the combination) — don't inline the POST again.
      await AdminApi.createUser({
        email: values.email,
        full_name: values.username, // Required field
        role: values.role,
        auth_type: values.authType,
        password: values.password,
        is_active: true,
      });

      // Closing the form unmounts it, so the next open starts empty.
      showAddUserForm = false;

      toastStore.success(
        $t('userManagement.userCreatedSuccess', { name: values.username || values.email })
      );

      // Refresh the user list
      onRefresh();
    } catch (err) {
      console.error('Error creating user:', err);
      toastStore.error(getErrorMessage(err, $t('userManagement.createUserFailed')));
    }
  }

  function sendInvitation() {
    return invites.send(() => {
      showInviteForm = false;
    });
  }

  /**
   * Toggle the invite form, resetting it on open.
   */
  function toggleInviteForm() {
    showInviteForm = !showInviteForm;
    if (showInviteForm) {
      showAddUserForm = false;
      invites.resetForm();
    }
  }

  /**
   * Hand a role `<select>` change to the account actions, putting the select back
   * if a confirmation is backed out of.
   * @param {string} userId
   * @param {Event} e
   */
  function handleUserRoleChange(userId, e) {
    const select = /** @type {HTMLSelectElement} */ (e.currentTarget);
    if (!select) return;

    const target = users.find((u) => u.uuid === userId);
    const previousRole = target?.role ?? 'user';
    accountActions.requestRoleChange(userId, target, select.value, () => {
      select.value = previousRole;
    });
  }

  /**
   * Open password reset modal for a user
   * @param {User} userToReset
   */
  function openPasswordResetModal(userToReset) {
    passwordResetUser = userToReset;
  }

  function closePasswordResetModal() {
    passwordResetUser = null;
  }

  /**
   * UUID of the row whose expiration-date editor is open, or null.
   * @type {string|null}
   */
  let expirationEditUuid = null;

  /**
   * Value bound to the open row's `<input type="date">`.
   * @type {string}
   */
  let expirationEditValue = '';

  /**
   * Open the inline expiration editor for a row (FedRAMP AC-2 time-boxed
   * accounts — `account_expires_at` was enforced on every request with no way
   * to ever set it; this is that write path).
   * @param {User} targetUser
   */
  function openExpirationEditor(targetUser) {
    expirationEditUuid = targetUser.uuid;
    expirationEditValue = toDateInputValue(targetUser.account_expires_at);
  }

  function closeExpirationEditor() {
    expirationEditUuid = null;
    expirationEditValue = '';
  }

  /**
   * Save (or clear, if the date field was emptied) the row's account_expires_at.
   * @param {User} targetUser
   */
  function saveExpiration(targetUser) {
    return accountActions.saveExpiration(targetUser, expirationEditValue, closeExpirationEditor);
  }

  /** Target for {@link LinkIdentityModal} (P1.3 — the account_linking operator remedy). */
  let linkIdentityModalOpen = false;
  /** @type {User|null} */
  let linkIdentityTarget = null;

  /** @param {User} targetUser */
  function openLinkIdentityModal(targetUser) {
    linkIdentityTarget = targetUser;
    linkIdentityModalOpen = true;
  }

  function closeLinkIdentityModal() {
    linkIdentityModalOpen = false;
  }

  function handleIdentityLinked() {
    onRefresh();
  }

  /**
   * Process search input
   * @param {Event} e
   */
  function handleSearchInput(e) {
    if (e.target && 'value' in e.target) {
      searchTerm = /** @type {HTMLInputElement} */ (e.target).value;
      searchDebounce.trigger();
    }
  }

  /**
   * Toggle add user form
   */
  function toggleAddUserForm() {
    showAddUserForm = !showAddUserForm;
    if (showAddUserForm) showInviteForm = false;
  }
</script>

<div class="user-management">
  <div class="table-controls">
    <div class="search-container">
      <input
        type="text"
        placeholder={$t('userManagement.searchPlaceholder')}
        on:input={handleSearchInput}
        value={searchTerm}
        title={$t('userManagement.searchTitle')}
      />
    </div>

    <div class="table-actions">
      <button
        type="button"
        on:click={toggleInviteForm}
        class="btn"
        class:btn-primary={!showInviteForm}
        class:btn-secondary={showInviteForm}
        title={showInviteForm
          ? $t('userManagement.cancelInvite')
          : $t('userManagement.inviteUserTitle')}
      >
        {showInviteForm ? $t('common.cancel') : $t('userManagement.inviteUser')}
      </button>

      <button
        type="button"
        on:click={toggleAddUserForm}
        class="btn btn-secondary"
        title={showAddUserForm
          ? $t('userManagement.cancelAddUser')
          : $t('userManagement.createNewUser')}
      >
        {showAddUserForm ? $t('common.cancel') : $t('userManagement.addUser')}
      </button>
    </div>
  </div>

  {#if showInviteForm}
    <UserInviteForm
      {inviteForm}
      {inviteSubmitting}
      {isSuperAdmin}
      {canElevate}
      {authTypeLabels}
      onSend={sendInvitation}
    />
  {/if}

  {#if showAddUserForm}
    <UserCreateForm {canElevate} {authTypeLabels} {passwordMinLength} onCreate={createUser} />
  {/if}

  {#if loading}
    <UsersLoading>{$t('userManagement.loadingUsers')}</UsersLoading>
  {:else if !users || users.length === 0}
    <EmptyState title={$t('userManagement.noUsersFound')} padding="2rem" />
  {:else}
    <UserTableFrame tableClass="user-management-table">
      <svelte:fragment slot="head">
        <th>{$t('userManagement.name')}</th>
        <th>{$t('userManagement.email')}</th>
        <th>{$t('userManagement.role')}</th>
        <th>{$t('userManagement.created')}</th>
        <th>{$t('common.actions')}</th>
      </svelte:fragment>
      {#each users as currentUser (currentUser.uuid)}
        <UserRow {currentUser} {roleLabels} onRoleChange={handleUserRoleChange}>
          <UserRowActions
            slot="actions"
            {currentUser}
            {currentUserId}
            pendingUuid={$pendingActionUuid}
            {accountActions}
            {onUserRecovery}
            onResetPassword={openPasswordResetModal}
            onLinkIdentity={openLinkIdentityModal}
            {expirationEditUuid}
            bind:expirationEditValue
            onOpenExpiration={openExpirationEditor}
            onCloseExpiration={closeExpirationEditor}
            onSaveExpiration={saveExpiration}
          />
        </UserRow>
      {/each}
    </UserTableFrame>
  {/if}

  <PendingInvitations
    invitations={$invitations}
    loading={$invitationsLoading}
    pendingUuid={$pendingInviteUuid}
    {roleLabels}
    {authTypeLabels}
    statusLabels={invitationStatusLabels}
    onRevoke={invites.revoke}
  />
</div>

<!-- Confirmation Modal -->
<ConfirmationModal
  bind:isOpen={$confirmOpen}
  title={$confirmTitle}
  message={$confirmMessage}
  confirmText={$confirmLabel || $t('common.delete')}
  cancelText={$t('common.cancel')}
  variant="danger"
  on:confirm={confirmDialog.confirm}
  on:cancel={confirmDialog.cancel}
  on:close={confirmDialog.cancel}
/>

<!-- Link External Identity Modal (P1.3) -->
<LinkIdentityModal
  bind:isOpen={linkIdentityModalOpen}
  targetUser={linkIdentityTarget}
  on:linked={handleIdentityLinked}
  on:close={closeLinkIdentityModal}
/>

<!-- Password Reset Modal -->
{#if passwordResetUser}
  <PasswordResetModal
    target={passwordResetUser}
    {passwordMinLength}
    onClose={closePasswordResetModal}
  />
{/if}

<style>
  .user-management {
    width: 100%;
    margin-bottom: var(--space-8);
  }

  .table-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3) var(--space-4);
    margin-bottom: var(--space-4);
  }

  .search-container {
    flex: 1 1 14rem;
  }

  .search-container input {
    width: 100%;
    padding: var(--space-2);
  }

  .table-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1-5);
  }

  @media (max-width: 768px) {
    .table-controls {
      flex-direction: column;
      align-items: stretch;
      gap: var(--space-2);
    }

    .search-container input {
      min-height: 44px;
      font-size: var(--font-size-base);
    }

    .table-actions {
      width: 100%;
    }

    .table-actions .btn {
      flex: 1 1 0;
      justify-content: center;
      min-height: 44px;
    }
  }
</style>
