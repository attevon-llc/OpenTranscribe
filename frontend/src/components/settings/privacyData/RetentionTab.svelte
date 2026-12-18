<!--
  RetentionTab.svelte — how long each kind of personal data is kept, in one place.

  The privacy layer's own retention values are edited here (the same form component as the Policy
  tab). Retention that another screen already edits (recordings, trash, chat, legal acceptance,
  erasure delays) is listed read-only with a button to the section that owns it, and the audit log
  value that is set by the environment is shown as such: no value has two editors. Recordings and
  chats are never deleted automatically unless an administrator turns that on there.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import PolicyFieldsForm from './PolicyFieldsForm.svelte';
  import {
    PrivacyApi,
    type LinkedPrivacySettings,
    type PrivacyPolicyAdmin,
  } from '$lib/api/privacy';
  import { LINKED_ROWS, RETENTION_FIELDS } from '$lib/settings/privacyPolicyFields';
  import { settingsModalStore, type SettingsSection } from '$stores/settings/settingsModalStore';
  import { t } from '$stores/app/locale';

  let policy: PrivacyPolicyAdmin | null = null;
  let loading = true;
  let loadFailed = false;

  async function load() {
    loading = true;
    loadFailed = false;
    try {
      policy = await PrivacyApi.getPolicy();
    } catch (error) {
      console.error('Failed to load the privacy retention settings:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  function valueText(value: boolean | number, unit: string | null): string {
    if (typeof value === 'boolean') return value ? $t('privacyData.on') : $t('privacyData.off');
    if (value === 0) return $t('privacyData.keepForever');
    return unit ? `${value} ${$t(unit)}` : String(value);
  }

  const open = (section: string) => settingsModalStore.setActiveSection(section as SettingsSection);

  onMount(() => {
    void load();
  });
</script>

<div class="retention-tab" data-testid="privacy-retention-tab">
  {#if loading}
    <SettingsSkeleton variant="rows" count={4} label={$t('common.loading')} />
  {:else if loadFailed || !policy}
    <p class="error" role="alert">{$t('privacyData.policy.loadError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else}
    <SettingsCard
      title={$t('privacyData.retention.ownTitle')}
      description={$t('privacyData.retention.ownIntro')}
    >
      <PolicyFieldsForm
        {policy}
        fields={RETENTION_FIELDS}
        formId="retention"
        on:saved={(e) => (policy = e.detail)}
      />
    </SettingsCard>

    <SettingsCard
      title={$t('privacyData.retention.linkedTitle')}
      description={$t('privacyData.retention.linkedIntro')}
    >
      <table class="settings-table" data-testid="retention-linked">
        <thead>
          <tr>
            <th scope="col">{$t('privacyData.retention.colData')}</th>
            <th scope="col">{$t('privacyData.retention.colValue')}</th>
            <th scope="col">{$t('privacyData.retention.colEditor')}</th>
          </tr>
        </thead>
        <tbody>
          {#each LINKED_ROWS as row (row.key)}
            {@const item = policy.linked[row.key as keyof LinkedPrivacySettings]}
            <tr>
              <td>{$t(row.label)}</td>
              <td>{valueText(item.value, row.unit)}</td>
              <td>
                {#if item.section_id}
                  <button
                    class="btn btn-secondary btn-sm"
                    type="button"
                    on:click={() => open(item.section_id ?? '')}
                  >
                    {$t('privacyData.retention.openEditor')}
                  </button>
                {:else}
                  <span class="meta">{$t('privacyData.retention.environmentOnly')}</span>
                {/if}
              </td>
            </tr>
          {/each}
        </tbody>
      </table>
    </SettingsCard>
  {/if}
</div>

<style>
  .retention-tab {
    display: flex;
    flex-direction: column;
    gap: var(--settings-card-gap);
  }

  .meta {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .error {
    color: var(--error-text);
  }
</style>
