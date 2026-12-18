<script lang="ts">
  import type { Writable } from 'svelte/store';
  import { t } from '$stores/locale';
  import AuthMailNotice from '$components/ui/AuthMailNotice.svelte';
  import {
    AUTH_TYPES,
    INVITE_EXPIRY_MIN_HOURS,
    INVITE_EXPIRY_MAX_HOURS,
  } from '$lib/api/invitations';
  import type { InvitationsController } from '$lib/users/invitationsController';
  import UserFormPanel from './UserFormPanel.svelte';

  /** Store: the invite form from `createInvitationsController`. */
  export let inviteForm: InvitationsController['form'];
  /** Store: an invitation is being sent. */
  export let inviteSubmitting: Writable<boolean>;
  /** Sends the invitation. */
  export let onSend: () => void = () => {};
  /** The viewer is a super_admin (shows the mail-readiness notice). */
  export let isSuperAdmin = false;
  /** The viewer may mint admin and super_admin accounts. */
  export let canElevate = false;
  export let authTypeLabels: Record<string, string> = {};
</script>

<UserFormPanel title={$t('userManagement.inviteUser')}>
  <p class="form-hint">{$t('userManagement.inviteDescription')}</p>
  <!-- The readiness read is super_admin-only like the designation it comes from, so a
       plain admin's request would only be refused; they get the 503 message instead. -->
  {#if isSuperAdmin}
    <AuthMailNotice context="invite" />
  {/if}

  <div class="form-group">
    <label for="invite-email">{$t('userManagement.email')}</label>
    <input
      type="email"
      id="invite-email"
      bind:value={$inviteForm.email}
      placeholder={$t('userManagement.email')}
      disabled={$inviteSubmitting}
      required
    />
  </div>

  <div class="form-group">
    <label for="invite-full-name">{$t('userManagement.fullName')}</label>
    <input
      type="text"
      id="invite-full-name"
      bind:value={$inviteForm.full_name}
      placeholder={$t('userManagement.fullName')}
      disabled={$inviteSubmitting}
    />
  </div>

  <div class="form-group">
    <label for="invite-role">{$t('userManagement.role')}</label>
    <select id="invite-role" bind:value={$inviteForm.role} disabled={$inviteSubmitting}>
      <option value="user">{$t('userManagement.roleUser')}</option>
      {#if canElevate}
        <!-- An invitation is a deferred account creation, so it inherits the
             same gate as POST /admin/users: only a super_admin may mint
             elevated accounts (the backend 403s otherwise). -->
        <option value="admin">{$t('userManagement.roleAdmin')}</option>
        <option value="super_admin">{$t('userManagement.roleSuperAdmin')}</option>
      {/if}
    </select>
    {#if canElevate && $inviteForm.role === 'super_admin'}
      <span class="role-warning">{$t('userManagement.superAdminWarning')}</span>
    {/if}
  </div>

  <div class="form-group">
    <label for="invite-auth-type">{$t('userManagement.authType')}</label>
    <select id="invite-auth-type" bind:value={$inviteForm.auth_type} disabled={$inviteSubmitting}>
      {#each AUTH_TYPES as authType (authType)}
        <option value={authType}>{authTypeLabels[authType] || authType}</option>
      {/each}
    </select>
    <span class="form-hint">{$t('userManagement.authTypeHint')}</span>
  </div>

  <div class="form-group">
    <label for="invite-expiry">{$t('userManagement.inviteExpiry')}</label>
    <input
      type="number"
      id="invite-expiry"
      bind:value={$inviteForm.expires_in_hours}
      min={INVITE_EXPIRY_MIN_HOURS}
      max={INVITE_EXPIRY_MAX_HOURS}
      disabled={$inviteSubmitting}
    />
    <span class="form-hint">
      {$t('userManagement.inviteExpiryHint', {
        min: INVITE_EXPIRY_MIN_HOURS,
        max: INVITE_EXPIRY_MAX_HOURS,
      })}
    </span>
  </div>

  <button
    on:click={onSend}
    class="create-button"
    disabled={$inviteSubmitting}
    title={$t('userManagement.inviteUserTitle')}
  >
    {$inviteSubmitting ? $t('userManagement.inviteSending') : $t('userManagement.sendInvite')}
  </button>
</UserFormPanel>
