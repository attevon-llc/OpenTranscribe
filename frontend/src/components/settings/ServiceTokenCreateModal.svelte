<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import FormField from '$components/ui/FormField.svelte';
  import { t } from '$stores/app/locale';
  import type {
    ServiceTokenCreateRequest,
    ServiceTokenScope,
  } from '$lib/api/serviceTokens';

  export let isOpen = false;
  export let busy = false;
  export let onClose: () => void;
  export let onSubmit: (payload: ServiceTokenCreateRequest) => void;

  const SCOPES: { value: ServiceTokenScope; label: string; help: string }[] = [
    {
      value: 'media:submit',
      label: 'settings.serviceTokens.scopeMediaSubmit',
      help: 'settings.serviceTokens.scopeMediaSubmitHelp',
    },
    {
      value: 'media:read',
      label: 'settings.serviceTokens.scopeMediaRead',
      help: 'settings.serviceTokens.scopeMediaReadHelp',
    },
    {
      value: 'media:delete',
      label: 'settings.serviceTokens.scopeMediaDelete',
      help: 'settings.serviceTokens.scopeMediaDeleteHelp',
    },
  ];
  const EXPIRY_DAYS = [30, 90, 180, 365];

  let name = '';
  let scopes: ServiceTokenScope[] = [];
  let expiresInDays = 90;
  let rateLimit = 120;
  let maxJobs = 2;

  function reset() {
    name = '';
    scopes = [];
    expiresInDays = 90;
    rateLimit = 120;
    maxJobs = 2;
  }
  // Fresh form on every open so a previous token's choices never carry over.
  $: if (isOpen) reset();

  $: valid = name.trim().length > 0 && scopes.length > 0;

  function submit() {
    if (!valid) return;
    onSubmit({
      name: name.trim(),
      scopes,
      expires_in_days: expiresInDays,
      rate_limit_per_minute: rateLimit,
      max_concurrent_jobs: maxJobs,
    });
  }
</script>

<BaseModal {isOpen} title={$t('settings.serviceTokens.addToken')} size="md" {onClose}>
  <div class="form-stack">
    <FormField id="svc-token-name" label={$t('settings.serviceTokens.tokenName')} labelSize="sm">
      <input
        id="svc-token-name"
        type="text"
        maxlength="255"
        bind:value={name}
        placeholder={$t('settings.serviceTokens.tokenNamePlaceholder')}
      />
    </FormField>

    <fieldset class="scopes">
      <legend>{$t('settings.serviceTokens.scopes')}</legend>
      {#each SCOPES as scope (scope.value)}
        <label class="scope-row">
          <input type="checkbox" bind:group={scopes} value={scope.value} />
          <span>
            <strong>{$t(scope.label)}</strong>
            <small>{$t(scope.help)}</small>
          </span>
        </label>
      {/each}
    </fieldset>

    <FormField
      id="svc-token-expiry"
      label={$t('settings.serviceTokens.expiresInDays')}
      hint={$t('settings.serviceTokens.expiresHelp')}
      labelSize="sm"
    >
      <select id="svc-token-expiry" bind:value={expiresInDays}>
        {#each EXPIRY_DAYS as days (days)}
          <option value={days}>{days}</option>
        {/each}
      </select>
    </FormField>

    <FormField
      id="svc-token-rate"
      label={$t('settings.serviceTokens.rateLimit')}
      hint={$t('settings.serviceTokens.rateLimitHelp')}
      labelSize="sm"
    >
      <input id="svc-token-rate" type="number" min="1" max="6000" bind:value={rateLimit} />
    </FormField>

    <FormField
      id="svc-token-jobs"
      label={$t('settings.serviceTokens.maxConcurrentJobs')}
      hint={$t('settings.serviceTokens.maxConcurrentJobsHelp')}
      labelSize="sm"
    >
      <input id="svc-token-jobs" type="number" min="1" max="50" bind:value={maxJobs} />
    </FormField>
  </div>
  <svelte:fragment slot="footer">
    <button type="button" class="btn btn-secondary" on:click={onClose}>
      {$t('common.cancel')}
    </button>
    <button type="button" class="btn btn-primary" disabled={!valid || busy} on:click={submit}>
      {$t('settings.serviceTokens.create')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .form-stack {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .scopes {
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-3);
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .scopes legend {
    font-size: var(--settings-help-size);
    font-weight: var(--font-weight-semibold);
    padding: 0 var(--space-1);
  }

  .scope-row {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
    font-size: var(--settings-help-size);
  }

  .scope-row small {
    display: block;
    color: var(--text-secondary);
  }

  :global(.form-field) input[type='text'],
  :global(.form-field) input[type='number'],
  :global(.form-field) select {
    width: 100%;
  }
</style>
