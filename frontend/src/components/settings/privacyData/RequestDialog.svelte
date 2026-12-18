<!--
  RequestDialog.svelte — record a data subject request that arrived outside the app (mail, phone,
  in person). The subject is a user of this deployment (their uuid) or a free-text reference for
  someone who is not; the server stamps the deadline from the received date.
-->
<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import {
    PrivacyRightsApi,
    type AdminDsrCreate,
    type DsrKind,
    type DsrOut,
    type RightsScope,
  } from '$lib/api/privacyRights';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { DSR_KINDS } from '$lib/settings/privacyRequestView';
  import { t } from '$stores/app/locale';

  export let isOpen = false;
  export let scope: RightsScope = 'admin';
  export let onClose: () => void = () => {};
  export let onRecorded: (request: DsrOut) => void = () => {};

  let kind: DsrKind = 'access';
  let subjectUuid = '';
  let subjectReference = '';
  let message = '';
  let receivedOn = '';
  let busy = false;
  let errorKey = '';
  let wasOpen = false;

  function syncOpen(open: boolean) {
    if (open === wasOpen) return;
    wasOpen = open;
    if (!open) return;
    kind = 'access';
    subjectUuid = '';
    subjectReference = '';
    message = '';
    receivedOn = '';
    errorKey = '';
  }
  $: syncOpen(isOpen);

  $: canSave = !busy && (subjectUuid.trim() !== '' || subjectReference.trim() !== '');

  async function save() {
    if (!canSave) return;
    busy = true;
    errorKey = '';
    const body: AdminDsrCreate = {
      kind,
      subject_user_uuid: subjectUuid.trim() || undefined,
      subject_reference: subjectReference.trim() || undefined,
      message: message.trim() || undefined,
      received_at: receivedOn ? new Date(`${receivedOn}T00:00:00`).toISOString() : undefined,
    };
    try {
      onRecorded(await PrivacyRightsApi.recordRequest(scope, body));
    } catch (error) {
      console.error('Failed to record the request:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.error.saveFailed');
    } finally {
      busy = false;
    }
  }
</script>

<BaseModal {isOpen} {onClose} size="md" title={$t('privacyData.requests.recordTitle')}>
  <form id="record-request-form" on:submit|preventDefault={save}>
    <label>
      <span>{$t('privacyData.requests.kind')}</span>
      <select bind:value={kind}>
        {#each DSR_KINDS as option (option.kind)}
          <option value={option.kind}>{$t(option.label)}</option>
        {/each}
      </select>
    </label>
    <label>
      <span>{$t('privacyData.requests.subjectUuid')}</span>
      <input type="text" bind:value={subjectUuid} dir="ltr" autocomplete="off" />
    </label>
    <label>
      <span>{$t('privacyData.requests.subjectReference')}</span>
      <input type="text" maxlength="200" bind:value={subjectReference} dir="auto" />
    </label>
    <label>
      <span>{$t('privacyData.requests.receivedOn')}</span>
      <input type="date" bind:value={receivedOn} />
    </label>
    <label>
      <span>{$t('privacyData.requests.message')}</span>
      <textarea rows="4" maxlength="2000" bind:value={message} dir="auto"></textarea>
    </label>
    <p class="hint">{$t('privacyData.requests.subjectHint')}</p>
    {#if errorKey}
      <p class="error" role="alert">{$t(errorKey)}</p>
    {/if}
  </form>

  <svelte:fragment slot="footer">
    <button class="btn btn-secondary" type="button" on:click={onClose}>
      {$t('common.cancel')}
    </button>
    <button class="btn btn-primary" type="submit" form="record-request-form" disabled={!canSave}>
      {$t('privacyData.requests.record')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  form {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  label {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--settings-label-size);
    font-weight: var(--font-weight-medium);
  }

  .hint {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .error {
    margin: 0;
    color: var(--error-text);
  }
</style>
