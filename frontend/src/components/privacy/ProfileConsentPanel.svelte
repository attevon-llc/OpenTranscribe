<!--
  ProfileConsentPanel.svelte — "Voice identification consent" of one speaker profile.

  Shows the consent the server holds (state, restriction, the notice it was given against and
  whether that text has since changed), and offers the four things a person can do about it:
  record a consent against the notice in force (the same switch shape as the per-recording
  control), withdraw it (deletes the voiceprints; `ProfileWithdrawDialog`), restrict the profile
  (kept, but not matched or updated) and export it. Every outcome is the server's; a 409
  `consent_notice_outdated` means the text changed while the dialog was open, so the notice is
  fetched again and the person confirms the new one.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import ProfileWithdrawDialog from '$components/privacy/ProfileWithdrawDialog.svelte';
  import {
    PrivacyApi,
    type ConsentState,
    type NoticeOut,
    type ProfileConsent,
    type ProfileConsentGrant,
  } from '$lib/api/privacy';
  import { PrivacyRightsApi } from '$lib/api/privacyRights';
  import { isNoticeOutdated, privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { getErrorStatus } from '$lib/utils/apiError';
  import { resetEffectivePrivacy } from '$stores/privacy/privacyPolicy';
  import { formatDateTime } from '$lib/utils/formatting';
  import { locale, t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  export let profileUuid: string;
  export let profileName = '';

  const STATE_KEY: Record<ConsentState, string> = {
    unspecified: 'privacyData.consent.state.unspecified',
    granted: 'privacyData.consent.state.granted',
    withdrawn: 'privacyData.consent.state.withdrawn',
  };

  type Method = ProfileConsentGrant['method'];

  let consent: ProfileConsent | null = null;
  let notice: NoticeOut | null = null;
  let loading = true;
  let loadFailed = false;
  let unavailable = false;
  let busy = false;
  let errorKey = '';
  let method: Method = 'subject_self';
  let evidence = '';
  let confirmed = false;
  let withdrawing = false;

  async function load() {
    loading = true;
    loadFailed = false;
    unavailable = false;
    try {
      consent = await PrivacyApi.getProfileConsent(profileUuid);
      await loadNotice();
    } catch (error) {
      console.error('Failed to load the profile consent:', error);
      if (getErrorStatus(error) === 404) unavailable = true;
      else loadFailed = true;
    } finally {
      loading = false;
    }
  }

  async function loadNotice() {
    const key = consent?.notice_key;
    const notices = await PrivacyApi.listNotices();
    notice = notices.find((n) => n.key === key) ?? null;
    confirmed = false;
  }

  async function grant() {
    if (!consent || !notice || busy) return;
    busy = true;
    errorKey = '';
    try {
      await PrivacyApi.grantProfileConsent(profileUuid, {
        purpose: 'cross_recording_identification',
        method,
        notice: {
          key: notice.key as ProfileConsentGrant['notice']['key'],
          version: notice.version,
          sha256: notice.sha256,
        },
        evidence_reference: evidence.trim() || undefined,
      });
      resetEffectivePrivacy();
      toastStore.success($t('privacyData.profile.granted'));
      await load();
    } catch (error) {
      console.error('Failed to record the profile consent:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.profile.grantError');
      if (isNoticeOutdated(error)) await loadNotice().catch(() => {});
    } finally {
      busy = false;
    }
  }

  async function restrict(next: boolean) {
    if (busy) return;
    busy = true;
    errorKey = '';
    try {
      await PrivacyApi.setProfileRestriction(profileUuid, next);
      resetEffectivePrivacy();
      await load();
    } catch (error) {
      console.error('Failed to change the restriction:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.profile.restrictError');
    } finally {
      busy = false;
    }
  }

  async function exportProfile() {
    if (busy) return;
    busy = true;
    errorKey = '';
    try {
      await PrivacyRightsApi.createMyExport('profile', profileUuid);
      toastStore.success($t('privacyData.profile.exportQueued'));
    } catch (error) {
      console.error('Failed to queue the profile export:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.export.requestError');
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    void load();
  });
</script>

<div class="panel" data-testid="profile-consent-panel">
  {#if loading}
    <SettingsSkeleton variant="rows" count={2} label={$t('common.loading')} />
  {:else if unavailable}
    <p class="meta" data-testid="profile-consent-unavailable">
      {$t('privacyData.profile.unavailable')}
    </p>
  {:else if loadFailed || !consent}
    <p class="error" role="alert">{$t('privacyData.profile.loadError')}</p>
    <button class="btn btn-secondary" type="button" on:click={load}>{$t('common.retry')}</button>
  {:else}
    <div class="status">
      <Badge
        variant={consent.state === 'granted'
          ? 'success'
          : consent.state === 'withdrawn'
            ? 'warning'
            : 'default'}
      >
        <span data-testid="profile-consent-state">{$t(STATE_KEY[consent.state])}</span>
      </Badge>
      {#if consent.restricted}
        <Badge variant="info">{$t('privacyData.consent.restricted')}</Badge>
      {/if}
      {#if consent.notice_outdated}
        <Badge variant="warning">{$t('privacyData.consent.outdated')}</Badge>
      {/if}
    </div>
    {#if consent.consent_required && consent.state !== 'granted'}
      <p class="meta">{$t('privacyData.profile.requiredHint')}</p>
    {/if}
    {#if consent.current_record}
      <p class="meta" data-testid="profile-consent-record">
        {$t('privacyData.profile.recorded', {
          when: formatDateTime(consent.current_record.recorded_at, '-', $locale),
        })}
        {#if consent.current_record.notice_key}
          · {consent.current_record.notice_key} v{consent.current_record.notice_version}
        {/if}
      </p>
    {/if}

    {#if consent.state !== 'granted' || consent.notice_outdated}
      <fieldset data-testid="profile-consent-grant">
        <legend>{$t('privacyData.profile.grantTitle')}</legend>
        {#if notice}
          <h5>{notice.title}</h5>
          <details>
            <summary>{$t('privacyData.notices.viewText')}</summary>
            <pre dir="auto">{notice.markdown}</pre>
          </details>
          <p class="meta">{$t('privacyData.notices.version', { version: notice.version })}</p>
        {/if}
        <label>
          <span>{$t('privacyData.profile.method')}</span>
          <select bind:value={method}>
            <option value="subject_self">{$t('privacyData.profile.methodSelf')}</option>
            <option value="written_release_on_file">
              {$t('privacyData.profile.methodRelease')}
            </option>
            <option value="admin_recorded">{$t('privacyData.profile.methodAdmin')}</option>
          </select>
        </label>
        {#if method === 'written_release_on_file'}
          <label>
            <span>{$t('privacyData.profile.evidence')}</span>
            <input type="text" maxlength="200" bind:value={evidence} dir="auto" />
          </label>
        {/if}
        <label class="check">
          <input type="checkbox" bind:checked={confirmed} />
          <span>{$t('privacyData.profile.confirmRead')}</span>
        </label>
        <button
          class="btn btn-primary"
          type="button"
          data-testid="profile-consent-record-button"
          disabled={busy || !confirmed || !notice || consent.restricted}
          on:click={grant}
        >
          {$t('privacyData.profile.record')}
        </button>
        {#if consent.restricted}
          <p class="meta">{$t('privacyData.error.profileRestricted')}</p>
        {/if}
      </fieldset>
    {/if}

    <div class="actions">
      {#if consent.state === 'granted'}
        <button
          class="btn btn-danger-outline"
          type="button"
          data-testid="profile-withdraw-open"
          disabled={busy}
          on:click={() => (withdrawing = true)}
        >
          {$t('privacyData.profile.withdraw')}
        </button>
      {/if}
      <button
        class="btn btn-secondary"
        type="button"
        disabled={busy}
        data-testid="profile-restrict"
        on:click={() => restrict(!consent?.restricted)}
      >
        {consent.restricted
          ? $t('privacyData.profile.unrestrict')
          : $t('privacyData.profile.restrict')}
      </button>
      <button
        class="btn btn-secondary"
        type="button"
        disabled={busy}
        data-testid="profile-export"
        on:click={exportProfile}
      >
        {$t('privacyData.profile.export')}
      </button>
    </div>
    <p class="meta">{$t('privacyData.profile.restrictHint')}</p>
    {#if errorKey}
      <p class="error" role="alert" data-testid="profile-consent-error">{$t(errorKey)}</p>
    {/if}
  {/if}
</div>

<ProfileWithdrawDialog
  isOpen={withdrawing}
  {profileUuid}
  {profileName}
  onClose={() => {
    withdrawing = false;
    void load();
  }}
/>

<style>
  .panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    font-size: var(--font-size-md);
    color: var(--text-color);
  }

  .status {
    display: flex;
    gap: var(--space-2);
    flex-wrap: wrap;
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

  h5 {
    margin: 0;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
  }

  pre {
    white-space: pre-wrap;
    margin: var(--space-2) 0 0;
    padding: var(--space-3);
    max-height: 16rem;
    overflow: auto;
    font-family: inherit;
    font-size: var(--font-size-sm);
    background: var(--surface-secondary);
    border-radius: var(--radius-md);
  }

  label {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
  }

  label.check {
    flex-direction: row;
    gap: var(--space-2);
    align-items: flex-start;
  }

  fieldset button {
    align-self: flex-start;
  }

  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .meta {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .error {
    margin: 0;
    color: var(--error-text);
  }
</style>
