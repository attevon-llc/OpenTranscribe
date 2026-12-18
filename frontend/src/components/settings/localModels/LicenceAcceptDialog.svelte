<!--
  LicenceAcceptDialog.svelte - the operator accepts a model's licence before it can be downloaded
  or loaded (D15). The acceptance is recorded with the administrator's account and the date, against
  the licence version (a hash) the server showed: a licence that changed meanwhile is refused and the
  dialog says to read it again. The licence text itself is the publisher's page, linked here; the
  terminal flows (setup, download script) print the pinned text before asking.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import { acceptModelLicence, type LicensedEntry } from '$lib/api/localModels';
  import { apiErrorCode, errorKeyFor } from '$lib/settings/localModelView';
  import { toastStore } from '$stores/app/toast';
  import { t } from '$stores/app/locale';

  export let entry: LicensedEntry | null = null;

  const dispatch = createEventDispatcher<{ accepted: string; close: void }>();
  let confirmed = false;
  let busy = false;
  let errorText = '';

  $: if (entry) {
    confirmed = false;
    errorText = '';
  }

  async function accept() {
    if (!entry || !entry.licence_version || !confirmed || busy) return;
    busy = true;
    errorText = '';
    try {
      await acceptModelLicence(entry.id, entry.licence_version);
      toastStore.success(
        $t('settings.localModels.licence.accepted', { model: entry.display_name })
      );
      dispatch('accepted', entry.id);
    } catch (err) {
      errorText = $t(errorKeyFor(apiErrorCode(err)));
    } finally {
      busy = false;
    }
  }
</script>

<BaseModal
  isOpen={entry !== null}
  title={entry ? $t('settings.localModels.licence.title', { model: entry.display_name }) : ''}
  onClose={() => dispatch('close')}
  size="sm"
  zIndex={1300}
  describedBy="licence-intro"
>
  {#if entry}
    <p id="licence-intro" class="intro">
      {$t('settings.localModels.licence.intro', {
        model: entry.display_name,
        licence: entry.licence_id,
      })}
    </p>
    <p class="link">
      <a href={entry.licence_url} target="_blank" rel="noopener noreferrer external">
        {$t('settings.localModels.licence.read')}
      </a>
    </p>
    <p class="version">
      {$t('settings.localModels.licence.version', {
        version: (entry.licence_version ?? '').slice(0, 12),
      })}
    </p>
    <label class="confirm">
      <input type="checkbox" bind:checked={confirmed} data-testid="licence-confirm" />
      <span>{$t('settings.localModels.licence.confirm')}</span>
    </label>
    {#if errorText}
      <p class="error" role="alert">{errorText}</p>
    {/if}
  {/if}

  <svelte:fragment slot="footer">
    <button
      type="button"
      class="btn btn-lg btn-secondary"
      data-testid="licence-cancel"
      on:click={() => dispatch('close')}
    >
      {$t('settings.localModels.licence.cancel')}
    </button>
    <button
      type="button"
      class="btn btn-lg btn-primary"
      data-testid="licence-accept"
      disabled={!confirmed || busy}
      on:click={accept}
    >
      {$t('settings.localModels.licence.accept')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  p {
    margin: 0 0 var(--space-3);
    color: var(--text-secondary);
    line-height: 1.5;
  }
  .version {
    font-family: var(--font-mono);
    font-size: var(--font-size-sm);
  }
  .confirm {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
    color: var(--text-color);
  }
  .error {
    margin-top: var(--space-3);
    color: var(--error-text);
  }
</style>
