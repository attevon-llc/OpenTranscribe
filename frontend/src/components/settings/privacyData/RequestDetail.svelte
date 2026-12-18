<!--
  RequestDetail.svelte — what an administrator can do with one open data subject request.

  The server decides what is allowed (409 `not_open`, `already_extended`, `link_mismatch`, 422
  `note_required`); this offers the three moves (start, close with an outcome, extend the
  deadline once) and the export that answers an access or export request, and shows what the
  server returned. A closed request is shown read-only.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import {
    DSR_CLOSED,
    PrivacyRightsApi,
    type DsrOut,
    type DsrPatch,
    type RightsScope,
  } from '$lib/api/privacyRights';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { CLOSE_OUTCOMES, OUTCOME_KEY } from '$lib/settings/privacyRequestView';
  import { formatDateTime } from '$lib/utils/formatting';
  import { locale, t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  export let request: DsrOut;
  export let scope: RightsScope;

  const dispatch = createEventDispatcher<{ changed: DsrOut }>();

  let closeStatus: 'completed' | 'rejected' = 'completed';
  let outcome: (typeof CLOSE_OUTCOMES)[number] = 'fulfilled';
  let note = '';
  let extendOn = '';
  let extendReason = '';
  let busy = false;
  let errorKey = '';

  $: open = !DSR_CLOSED.includes(request.status);
  $: canExport =
    open &&
    request.subject_user_uuid !== null &&
    request.subject_user_uuid !== undefined &&
    (request.kind === 'access' || request.kind === 'export');

  async function patch(body: DsrPatch) {
    if (busy) return;
    busy = true;
    errorKey = '';
    try {
      const next = await PrivacyRightsApi.patchRequest(scope, request.uuid, body);
      dispatch('changed', next);
    } catch (error) {
      console.error('Failed to update the request:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.error.saveFailed');
    } finally {
      busy = false;
    }
  }

  const start = () => patch({ status: 'in_progress' });
  const close = () =>
    patch({ status: closeStatus, outcome, response_note: note.trim() || undefined });
  const extend = () =>
    patch({
      extended_due_at: new Date(`${extendOn}T00:00:00`).toISOString(),
      extension_reason: extendReason.trim(),
    });

  async function exportData() {
    if (busy || !request.subject_user_uuid) return;
    busy = true;
    errorKey = '';
    try {
      const created =
        scope === 'admin'
          ? await PrivacyRightsApi.createAdminExport({
              user_uuid: request.subject_user_uuid,
              scope: 'account',
              dsr_uuid: request.uuid,
            })
          : await PrivacyRightsApi.createOrgExport(request.subject_user_uuid, request.uuid);
      dispatch('changed', { ...request, export: created });
      toastStore.success($t('privacyData.requests.exportQueued'));
    } catch (error) {
      console.error('Failed to queue the export:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.error.saveFailed');
    } finally {
      busy = false;
    }
  }
</script>

<div class="detail" data-testid="request-detail">
  {#if request.message}
    <p class="message" dir="auto">{request.message}</p>
  {/if}
  <dl>
    <dt>{$t('privacyData.requests.received')}</dt>
    <dd>{formatDateTime(request.received_at, '-', $locale)}</dd>
    <dt>{$t('privacyData.requests.due')}</dt>
    <dd>{formatDateTime(request.effective_due_at, '-', $locale)}</dd>
    {#if request.extension_reason}
      <dt>{$t('privacyData.requests.extension')}</dt>
      <dd dir="auto">{request.extension_reason}</dd>
    {/if}
    {#if request.outcome}
      <dt>{$t('privacyData.requests.outcomeLabel')}</dt>
      <dd>{$t(OUTCOME_KEY[request.outcome])}</dd>
    {/if}
    {#if request.response_note}
      <dt>{$t('privacyData.requests.note')}</dt>
      <dd dir="auto">{request.response_note}</dd>
    {/if}
    {#if request.export}
      <dt>{$t('privacyData.requests.linkedExport')}</dt>
      <dd>{request.export.status}</dd>
    {/if}
  </dl>

  {#if open}
    <div class="moves">
      {#if request.status === 'received'}
        <button class="btn btn-secondary" type="button" disabled={busy} on:click={start}>
          {$t('privacyData.requests.start')}
        </button>
      {/if}
      {#if canExport && !request.export}
        <button class="btn btn-secondary" type="button" disabled={busy} on:click={exportData}>
          {$t('privacyData.requests.createExport')}
        </button>
      {/if}
    </div>

    <fieldset>
      <legend>{$t('privacyData.requests.closeTitle')}</legend>
      <label>
        <span>{$t('privacyData.requests.closeAs')}</span>
        <select bind:value={closeStatus}>
          <option value="completed">{$t('privacyData.requests.status.completed')}</option>
          <option value="rejected">{$t('privacyData.requests.status.rejected')}</option>
        </select>
      </label>
      <label>
        <span>{$t('privacyData.requests.outcomeLabel')}</span>
        <select bind:value={outcome}>
          {#each CLOSE_OUTCOMES as option (option)}
            <option value={option}>{$t(OUTCOME_KEY[option])}</option>
          {/each}
        </select>
      </label>
      <label>
        <span>{$t('privacyData.requests.note')}</span>
        <textarea rows="3" maxlength="2000" bind:value={note} dir="auto"></textarea>
      </label>
      <button class="btn btn-primary" type="button" disabled={busy} on:click={close}>
        {$t('privacyData.requests.close')}
      </button>
    </fieldset>

    {#if !request.extended_due_at}
      <fieldset>
        <legend>{$t('privacyData.requests.extendTitle')}</legend>
        <label>
          <span>{$t('privacyData.requests.extendUntil')}</span>
          <input type="date" bind:value={extendOn} />
        </label>
        <label>
          <span>{$t('privacyData.requests.extendReason')}</span>
          <input type="text" maxlength="500" bind:value={extendReason} dir="auto" />
        </label>
        <button
          class="btn btn-secondary"
          type="button"
          disabled={busy || !extendOn || !extendReason.trim()}
          on:click={extend}
        >
          {$t('privacyData.requests.extend')}
        </button>
      </fieldset>
    {/if}
  {/if}

  {#if errorKey}
    <p class="error" role="alert">{$t(errorKey)}</p>
  {/if}
</div>

<style>
  .detail {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    padding: var(--space-3);
    background: var(--surface-secondary);
    border-radius: var(--radius-md);
  }

  dl {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: var(--space-1) var(--space-3);
    margin: 0;
    font-size: var(--settings-text-size);
  }

  dt {
    color: var(--text-secondary);
  }

  dd {
    margin: 0;
  }

  .message {
    margin: 0;
    white-space: pre-wrap;
  }

  .moves {
    display: flex;
    gap: var(--space-2);
  }

  fieldset {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-3);
  }

  legend {
    padding: 0 var(--space-1-5);
    font-weight: var(--font-weight-medium);
  }

  label {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--settings-label-size);
  }

  fieldset button {
    align-self: flex-start;
  }

  .error {
    margin: 0;
    color: var(--error-text);
  }
</style>
