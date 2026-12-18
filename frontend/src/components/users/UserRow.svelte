<script>
  import { t, locale } from '$stores/locale';
  import { formatDateTime } from '$lib/utils/formatting';
  import Badge from '$components/ui/Badge.svelte';
  import { AUTH_TYPE_SERVICE } from '$lib/users/rowPermissions';

  /** @type {import('$lib/users/userTypes').TableUser} */
  export let currentUser;
  /** @type {Record<string, string>} */
  export let roleLabels = {};
  /** @type {(userId: string, event: Event) => void} */
  export let onRoleChange = () => {};

  // What this viewer may do on this row: the server's allowed_actions.
  $: can = new Set(currentUser.allowed_actions ?? []);
</script>

<tr>
  <td>
    {currentUser.full_name || $t('userManagement.notAvailable')}
    {#if currentUser.is_active === false}
      <Badge variant="error" class="status-badge">
        {$t('userManagement.inactiveBadge')}
      </Badge>
    {/if}
    <!-- Admission state (v381). `approved` is the overwhelming majority
             and the backend's default, so only the two held states are
             badged — chipping every row "Approved" would be noise. -->
    {#if currentUser.auth_type === AUTH_TYPE_SERVICE}
      <Badge variant="info" class="status-badge">
        {$t('userManagement.serviceAccountBadge')}
      </Badge>
    {/if}
    {#if currentUser.approval_status === 'pending'}
      <Badge variant="info" class="status-badge">
        {$t('userManagement.pendingBadge')}
      </Badge>
    {:else if currentUser.approval_status === 'rejected'}
      <Badge variant="error" class="status-badge">
        {$t('userManagement.rejectedBadge')}
      </Badge>
    {/if}
  </td>
  <td>
    {currentUser.email}
    <!-- Only meaningful for local accounts: an external identity's
             address is asserted by its IdP (ExternalIdentity.email_verified,
             a separate flag), so `email_verified` is false there by default
             and badging it would libel every LDAP/OIDC user. -->
    {#if currentUser.auth_type === 'local' && currentUser.email_verified === false}
      <Badge variant="warning" class="status-badge">
        {$t('userManagement.unverifiedBadge')}
      </Badge>
    {/if}
  </td>
  <td>
    <!-- Role changes require super_admin server-side
             (PUT /admin/users/{uuid}/role). A plain admin used to get a
             select they could not act on: picking "Administrator" just
             returned 403. A super_admin row also had no matching option,
             so it rendered blank and any accidental change silently
             demoted the account. Both cases now render as static text. -->
    {#if can.has('change_role')}
      <select
        value={currentUser.role}
        on:change={(e) => onRoleChange(currentUser.uuid, e)}
        title={$t('userManagement.changeRoleFor', {
          name: currentUser.full_name || currentUser.email,
        })}
      >
        <option value="user">{$t('userManagement.roleUser')}</option>
        <option value="admin">{$t('userManagement.roleAdmin')}</option>
        <option value="super_admin">{$t('userManagement.roleSuperAdmin')}</option>
      </select>
    {:else}
      <span class="current-role">
        {roleLabels[currentUser.role] || currentUser.role}
      </span>
    {/if}
  </td>
  <td>
    {formatDateTime(currentUser.created_at, $t('userManagement.notAvailable'), $locale)}
  </td>
  <td>
    <slot name="actions" />
  </td>
</tr>

<style>
  .current-role {
    font-weight: var(--font-weight-semibold);
    text-transform: capitalize;
  }
</style>
