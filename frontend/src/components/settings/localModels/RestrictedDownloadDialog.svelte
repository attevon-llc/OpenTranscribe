<!--
  RestrictedDownloadDialog.svelte - the operator acknowledges a non-commercial licence before the
  download of a restricted model (D4). The licence stays the publisher's page, linked here; the
  server refuses the download without the acknowledged licence id, so this dialog is the only way
  to start one. It records nothing itself: the recorded acceptance is LicenceAcceptDialog's (D15).
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import type { LocalModelEntry } from '$lib/api/localModels';
  import { t } from '$stores/app/locale';

  export let entry: LocalModelEntry | null = null;

  const dispatch = createEventDispatcher<{ confirm: string; close: void }>();
  let confirmed = false;

  $: if (entry) confirmed = false;
</script>

<BaseModal
  isOpen={entry !== null}
  title={entry ? $t('settings.localModels.restricted.title', { model: entry.display_name }) : ''}
  onClose={() => dispatch('close')}
  size="sm"
  zIndex={1300}
  describedBy="restricted-intro"
>
  {#if entry}
    <p id="restricted-intro" class="intro">
      {$t('settings.localModels.restricted.intro', {
        model: entry.display_name,
        licence: entry.licence_id,
      })}
    </p>
    <p class="link">
      <a href={entry.licence_url} target="_blank" rel="noopener noreferrer external">
        {$t('settings.localModels.licence.read')}
      </a>
    </p>
    <label class="confirm">
      <input type="checkbox" bind:checked={confirmed} data-testid="restricted-confirm" />
      <span>{$t('settings.localModels.restricted.confirm')}</span>
    </label>
  {/if}

  <svelte:fragment slot="footer">
    <button
      type="button"
      class="btn btn-lg btn-secondary"
      data-testid="restricted-cancel"
      on:click={() => dispatch('close')}
    >
      {$t('settings.localModels.licence.cancel')}
    </button>
    <button
      type="button"
      class="btn btn-lg btn-primary"
      data-testid="restricted-download"
      disabled={!confirmed}
      on:click={() => entry && dispatch('confirm', entry.id)}
    >
      {$t('settings.localModels.restricted.download')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  p {
    margin: 0 0 var(--space-3);
    color: var(--text-secondary);
    line-height: 1.5;
  }
  .confirm {
    display: flex;
    gap: var(--space-2);
    align-items: flex-start;
    color: var(--text-color);
  }
</style>
