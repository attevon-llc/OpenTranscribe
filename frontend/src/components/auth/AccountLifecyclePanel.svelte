<script lang="ts">
  import { logout, clearAccountLifecycle } from '$stores/auth/auth';
  import { t } from '$stores/locale';
  import type { PasswordRequirement } from '$lib/auth/passwordPolicy';
  import AuthLifecycleShell from '$components/auth/AuthLifecycleShell.svelte';
  import AuthPanelActions from '$components/auth/AuthPanelActions.svelte';
  import AuthLinkButton from '$components/auth/AuthLinkButton.svelte';
  import ForcedPasswordChangePanel from '$components/auth/ForcedPasswordChangePanel.svelte';

  /**
   * An account-lifecycle hold. These states arrive as a 403 whose `detail` is an OBJECT carrying a
   * machine-readable `code`; we branch on that code, never on the prose, which is server-owned
   * and rendered as-is. `banner_acknowledgment_required` is handled by the consent modal and is
   * never passed here.
   */
  export let code: string;
  export let message = '';
  export let passwordRequirements: PasswordRequirement[] = [];
</script>

{#if code === 'password_change_required'}
  <ForcedPasswordChangePanel {message} requirements={passwordRequirements} on:abandon />
{:else if code === 'account_pending_approval'}
  <!-- Awaiting an administrator's decision (v381). The session is still live and the hold clears
     the instant the queue is worked, but no route is exempt from the gate, so this is a blocking
     screen rather than a toast that would otherwise fire once per refused request, forever.
     Logout must stay reachable or a pending user is stuck in the app with no way out. -->
  <AuthLifecycleShell
    title={$t('auth.pendingApproval.title')}
    message={message || $t('auth.pendingApproval.description')}
    hint={$t('auth.pendingApproval.hint')}
  >
    <AuthPanelActions>
      <AuthLinkButton on:click={() => window.location.reload()}>
        {$t('auth.pendingApproval.checkAgain')}
      </AuthLinkButton>
      <AuthLinkButton cancel on:click={() => logout()}>{$t('nav.logout')}</AuthLinkButton>
    </AuthPanelActions>
  </AuthLifecycleShell>
{:else if code === 'account_rejected'}
  <!-- Refused by an administrator. Unlike "pending" this bites whether or not approval is still
     required, the session has already been torn down, and there is nothing to wait for. Terminal
     by design. -->
  <AuthLifecycleShell
    title={$t('auth.accountRejected.title')}
    message={message || $t('auth.accountRejected.description')}
    hint={$t('auth.accountRejected.contactAdmin')}
  >
    <AuthPanelActions>
      <AuthLinkButton on:click={clearAccountLifecycle}>{$t('auth.backToLogin')}</AuthLinkButton>
    </AuthPanelActions>
  </AuthLifecycleShell>
{:else}
  <!-- Expired account: no self-service remedy exists, and the session has already been torn
     down. Terminal state by design. -->
  <AuthLifecycleShell
    title={$t('auth.accountExpired.title')}
    message={message || $t('auth.accountExpired.description')}
    hint={$t('auth.accountExpired.contactAdmin')}
  >
    <AuthPanelActions>
      <AuthLinkButton on:click={clearAccountLifecycle}>{$t('auth.backToLogin')}</AuthLinkButton>
    </AuthPanelActions>
  </AuthLifecycleShell>
{/if}
