<script>
  import { t, locale } from '$stores/locale';
  import { formatDateTime } from '$lib/utils/formatting';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import { badgeVariantForStatus } from '$lib/fileStatus/statusVariant';
  import UsersLoading from './UsersLoading.svelte';
  import UserTableFrame from './UserTableFrame.svelte';

  /** @type {Array<import('$lib/api/invitations').Invitation>} */
  export let invitations = [];
  export let loading = false;
  /** UUID of the invitation being revoked, or null. */
  /** @type {string|null} */
  export let pendingUuid = null;
  /** @type {Record<string, string>} */
  export let roleLabels = {};
  /** @type {Record<string, string>} */
  export let authTypeLabels = {};
  /** Labels for the server-computed `status`; it is never re-derived here. */
  /** @type {Record<string, string>} */
  export let statusLabels = {};
  /** @type {(invitation: import('$lib/api/invitations').Invitation) => void} */
  export let onRevoke = () => {};
</script>

<!-- Pending invitations. `status` is computed server-side; this renders it. -->
<section class="invitations-section">
  <h4>{$t('userManagement.pendingInvitations')}</h4>
  {#if loading}
    <UsersLoading>{$t('userManagement.loadingInvitations')}</UsersLoading>
  {:else if invitations.length === 0}
    <EmptyState title={$t('userManagement.noPendingInvitations')} padding="1.5rem" />
  {:else}
    <UserTableFrame>
      <svelte:fragment slot="head">
        <th>{$t('userManagement.email')}</th>
        <th>{$t('userManagement.role')}</th>
        <th>{$t('userManagement.authType')}</th>
        <th>{$t('userManagement.invitationStatus')}</th>
        <th>{$t('userManagement.inviteExpires')}</th>
        <th>{$t('common.actions')}</th>
      </svelte:fragment>
      {#each invitations as invitation (invitation.uuid)}
        <tr>
          <td>
            {invitation.email}
            {#if invitation.full_name}
              <span class="invite-name">{invitation.full_name}</span>
            {/if}
          </td>
          <td>{roleLabels[invitation.role] || invitation.role}</td>
          <td>{authTypeLabels[invitation.auth_type] || invitation.auth_type}</td>
          <td>
            <Badge variant={badgeVariantForStatus(invitation.status)} class="status-badge">
              {statusLabels[invitation.status] || invitation.status}
            </Badge>
          </td>
          <td>
            {formatDateTime(invitation.expires_at, $t('userManagement.notAvailable'), $locale)}
          </td>
          <td>
            <div class="table-actions">
              <button
                class="icon-button delete-button"
                disabled={pendingUuid === invitation.uuid}
                on:click={() => onRevoke(invitation)}
                title={$t('userManagement.revokeInvitationFor', { email: invitation.email })}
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
                  <circle cx="12" cy="12" r="10" />
                  <line x1="4.9" y1="4.9" x2="19.1" y2="19.1" />
                </svg>
              </button>
            </div>
          </td>
        </tr>
      {/each}
    </UserTableFrame>
  {/if}
</section>

<style>
  .invitations-section {
    margin-top: var(--space-8);
  }

  .invitations-section h4 {
    font-size: var(--settings-card-title-size);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    margin-bottom: var(--space-3);
  }

  .invite-name {
    display: block;
    color: var(--text-secondary);
    font-size: var(--settings-badge-size);
  }
</style>
