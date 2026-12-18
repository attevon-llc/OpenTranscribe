<!--
  MyRequestsPanel.svelte — the caller's own data requests (access, export, erasure, rectification,
  restriction, objection): make one, see where it stands, cancel one that is still open.

  The server logs each request, applies the deadline and may act on it (an export request queues an
  export; an erasure request goes to the self-erasure flow when that is on and asks for the
  password or an authenticator code again, 403 `reauth_required`). This shows what it answered.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import { DSR_CLOSED, PrivacyRightsApi, type DsrKind, type DsrOut } from '$lib/api/privacyRights';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import {
    DSR_KINDS,
    KIND_KEY,
    OUTCOME_KEY,
    STATUS_KEY,
    STATUS_VARIANT,
  } from '$lib/settings/privacyRequestView';
  import { formatDateTime } from '$lib/utils/formatting';
  import { locale, t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  let items: DsrOut[] = [];
  let nextCursor: string | null = null;
  let loading = true;
  let loadFailed = false;
  let kind: DsrKind = 'access';
  let message = '';
  let password = '';
  let mfaCode = '';
  let busy = false;
  let errorKey = '';

  async function load() {
    try {
      const page = await PrivacyRightsApi.listMyRequests();
      items = page.items;
      nextCursor = page.next_cursor ?? null;
      loadFailed = false;
    } catch (error) {
      console.error('Failed to load my requests:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  async function more() {
    if (!nextCursor) return;
    try {
      const page = await PrivacyRightsApi.listMyRequests(nextCursor);
      items = [...items, ...page.items];
      nextCursor = page.next_cursor ?? null;
    } catch (error) {
      console.error('Failed to load more requests:', error);
    }
  }

  async function submit() {
    if (busy) return;
    busy = true;
    errorKey = '';
    try {
      const created = await PrivacyRightsApi.createMyRequest({
        kind,
        message: message.trim() || undefined,
        password: kind === 'erasure' && password ? password : undefined,
        mfa_code: kind === 'erasure' && mfaCode ? mfaCode : undefined,
      });
      items = [created, ...items];
      message = '';
      password = '';
      mfaCode = '';
      toastStore.success($t('privacyData.mine.requestSent'));
    } catch (error) {
      console.error('Failed to send the request:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.mine.requestError');
    } finally {
      busy = false;
    }
  }

  async function cancel(item: DsrOut) {
    try {
      const next = await PrivacyRightsApi.cancelMyRequest(item.uuid);
      items = items.map((i) => (i.uuid === next.uuid ? next : i));
    } catch (error) {
      console.error('Failed to cancel the request:', error);
      toastStore.error($t(privacyDataErrorKey(error, 'privacyData.mine.cancelError')));
      await load();
    }
  }

  onMount(() => {
    void load();
  });
</script>

<SettingsCard
  title={$t('privacyData.mine.requestsTitle')}
  description={$t('privacyData.mine.requestsIntro')}
>
  <form on:submit|preventDefault={submit}>
    <label>
      <span>{$t('privacyData.requests.kind')}</span>
      <select bind:value={kind} data-testid="my-request-kind">
        {#each DSR_KINDS as option (option.kind)}
          <option value={option.kind}>{$t(option.label)}</option>
        {/each}
      </select>
    </label>
    <label>
      <span>{$t('privacyData.requests.message')}</span>
      <textarea rows="3" maxlength="2000" bind:value={message} dir="auto"></textarea>
    </label>
    {#if kind === 'erasure'}
      <p class="hint">{$t('privacyData.mine.erasureHint')}</p>
      <label>
        <span>{$t('privacyData.mine.password')}</span>
        <input type="password" autocomplete="current-password" bind:value={password} />
      </label>
      <label>
        <span>{$t('privacyData.mine.mfaCode')}</span>
        <input
          type="text"
          inputmode="numeric"
          maxlength="16"
          autocomplete="one-time-code"
          bind:value={mfaCode}
          dir="ltr"
        />
      </label>
    {/if}
    {#if errorKey}
      <p class="error" role="alert" data-testid="my-request-error">{$t(errorKey)}</p>
    {/if}
    <button class="btn btn-primary" type="submit" disabled={busy} data-testid="my-request-send">
      {$t('privacyData.mine.sendRequest')}
    </button>
  </form>

  {#if loading}
    <SettingsSkeleton variant="rows" count={2} label={$t('common.loading')} />
  {:else if loadFailed && items.length === 0}
    <p class="error" role="alert">{$t('privacyData.mine.requestsLoadError')}</p>
  {:else if items.length > 0}
    <ul class="list" data-testid="my-request-list">
      {#each items as item (item.uuid)}
        <li>
          <strong>{$t(KIND_KEY[item.kind])}</strong>
          <Badge variant={STATUS_VARIANT[item.status]}>{$t(STATUS_KEY[item.status])}</Badge>
          {#if item.overdue}<Badge variant="error">{$t('privacyData.requests.overdue')}</Badge>{/if}
          <span class="meta">
            {$t('privacyData.requests.due')}: {formatDateTime(item.effective_due_at, '-', $locale)}
            {#if item.outcome}· {$t(OUTCOME_KEY[item.outcome])}{/if}
          </span>
          {#if !DSR_CLOSED.includes(item.status)}
            <button class="btn btn-secondary btn-sm" type="button" on:click={() => cancel(item)}>
              {$t('privacyData.mine.cancelRequest')}
            </button>
          {/if}
        </li>
      {/each}
    </ul>
    {#if nextCursor}
      <button class="btn btn-secondary" type="button" on:click={more}>
        {$t('privacyData.loadMore')}
      </button>
    {/if}
  {/if}
</SettingsCard>

<style>
  form {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin-block-end: var(--space-4);
  }

  label {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--settings-label-size);
    font-weight: var(--font-weight-medium);
  }

  form button {
    align-self: flex-start;
  }

  .list {
    list-style: none;
    margin: 0 0 var(--space-3);
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  li {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: center;
  }

  .meta,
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
