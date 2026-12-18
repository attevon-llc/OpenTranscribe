<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import FormField from '$components/ui/FormField.svelte';
  import { t } from '$stores/app/locale';
  import type { ServiceToken, ServiceTokenRotateRequest } from '$lib/api/serviceTokens';

  export let token: ServiceToken | null = null;
  export let busy = false;
  export let onClose: () => void;
  export let onSubmit: (payload: ServiceTokenRotateRequest) => void;

  const GRACE_HOURS = [0, 1, 24, 72, 168];
  const EXPIRY_DAYS = [30, 90, 180, 365];

  let graceHours = 24;
  let expiresInDays = 90;

  function reset() {
    graceHours = 24;
    expiresInDays = 90;
  }
  $: if (token) reset();
</script>

<BaseModal
  isOpen={token !== null}
  title={$t('settings.serviceTokens.rotateTitle', { name: token?.name ?? '' })}
  size="sm"
  {onClose}
>
  <div class="form-stack">
    <FormField
      id="svc-rotate-grace"
      label={$t('settings.serviceTokens.rotateGrace')}
      hint={$t('settings.serviceTokens.rotateGraceHelp')}
      labelSize="sm"
    >
      <select id="svc-rotate-grace" bind:value={graceHours}>
        {#each GRACE_HOURS as hours (hours)}
          <option value={hours}>{hours}</option>
        {/each}
      </select>
    </FormField>
    <FormField
      id="svc-rotate-expiry"
      label={$t('settings.serviceTokens.expiresInDays')}
      hint={$t('settings.serviceTokens.expiresHelp')}
      labelSize="sm"
    >
      <select id="svc-rotate-expiry" bind:value={expiresInDays}>
        {#each EXPIRY_DAYS as days (days)}
          <option value={days}>{days}</option>
        {/each}
      </select>
    </FormField>
  </div>
  <svelte:fragment slot="footer">
    <button type="button" class="btn btn-secondary" on:click={onClose}>
      {$t('common.cancel')}
    </button>
    <button
      type="button"
      class="btn btn-primary"
      disabled={busy}
      on:click={() =>
        onSubmit({ grace_period_hours: graceHours, expires_in_days: expiresInDays })}
    >
      {$t('settings.serviceTokens.rotate')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .form-stack {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  :global(.form-field) select {
    width: 100%;
  }
</style>
