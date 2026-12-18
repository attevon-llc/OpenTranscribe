<!--
  MyConsentCard.svelte — the caller's own consent, as the server counts it.

  How many of my speaker profiles and recordings are in each consent state, whether the
  deployment requires consent, and a page of my profiles with their state. Nothing is computed
  here; withdrawing or granting happens on the speaker profile itself.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import { PrivacyApi, type ConsentState, type MyConsentSummary } from '$lib/api/privacy';
  import { t } from '$stores/app/locale';

  const STATE_KEY: Record<ConsentState, string> = {
    unspecified: 'privacyData.consent.state.unspecified',
    granted: 'privacyData.consent.state.granted',
    withdrawn: 'privacyData.consent.state.withdrawn',
  };

  let summary: MyConsentSummary | null = null;
  let loading = true;
  let loadFailed = false;

  async function load() {
    loading = true;
    loadFailed = false;
    try {
      summary = await PrivacyApi.getMyConsent();
    } catch (error) {
      console.error('Failed to load my consent summary:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  onMount(() => {
    void load();
  });
</script>

<SettingsCard
  title={$t('privacyData.mine.consentTitle')}
  description={$t('privacyData.mine.consentIntro')}
>
  {#if loading}
    <SettingsSkeleton variant="rows" count={2} label={$t('common.loading')} />
  {:else if loadFailed || !summary}
    <p class="error" role="alert">{$t('privacyData.mine.consentError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else}
    <dl data-testid="my-consent-counts">
      <dt>{$t('privacyData.mine.profiles')}</dt>
      <dd>
        {$t('privacyData.mine.countsProfiles', {
          granted: summary.profiles.granted,
          unspecified: summary.profiles.unspecified,
          withdrawn: summary.profiles.withdrawn ?? 0,
        })}
      </dd>
      <dt>{$t('privacyData.mine.recordings')}</dt>
      <dd>
        {$t('privacyData.mine.countsFiles', {
          granted: summary.files.granted,
          unspecified: summary.files.unspecified,
          declined: summary.files.declined ?? 0,
        })}
      </dd>
    </dl>
    {#if summary.consent_required || summary.upload_consent_required}
      <p class="note" data-testid="my-consent-required">{$t('privacyData.mine.consentRequired')}</p>
    {/if}
    {#if summary.profile_rows.items.length > 0}
      <ul class="profiles" data-testid="my-consent-profiles">
        {#each summary.profile_rows.items as row (row.profile_uuid)}
          <li>
            <span dir="auto">{row.name}</span>
            <Badge
              variant={row.state === 'granted'
                ? 'success'
                : row.state === 'withdrawn'
                  ? 'warning'
                  : 'default'}
            >
              {$t(STATE_KEY[row.state])}
            </Badge>
            {#if row.notice_outdated}
              <Badge variant="warning">{$t('privacyData.consent.outdated')}</Badge>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}
  {/if}
</SettingsCard>

<style>
  dl {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: var(--space-1) var(--space-3);
    margin: 0 0 var(--space-3);
    font-size: var(--settings-text-size);
  }

  dt {
    color: var(--text-secondary);
  }

  dd {
    margin: 0;
  }

  .note {
    margin: 0 0 var(--space-3);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .profiles {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
  }

  .profiles li {
    display: flex;
    gap: var(--space-2);
    align-items: center;
  }

  .error {
    color: var(--error-text);
  }
</style>
