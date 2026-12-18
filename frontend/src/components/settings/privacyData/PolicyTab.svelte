<!--
  PolicyTab.svelte — the privacy policy of the deployment (super_admin).

  Presets first (a one-step way to write a set of settings, with a diff to confirm), then the
  three instance switches with their purges (`InstancePrivacyCard`, the one editor of those),
  the consent and request settings, and the consent notices. The policy is read once here and
  handed down; a save or a preset apply replaces it, so every card shows the same numbers.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import InstancePrivacyCard from '$components/settings/InstancePrivacyCard.svelte';
  import PresetPicker from './PresetPicker.svelte';
  import PolicyFieldsForm from './PolicyFieldsForm.svelte';
  import NoticeEditor from './NoticeEditor.svelte';
  import { PrivacyApi, type PrivacyPolicyAdmin } from '$lib/api/privacy';
  import { POLICY_FIELDS } from '$lib/settings/privacyPolicyFields';
  import { t } from '$stores/app/locale';

  let policy: PrivacyPolicyAdmin | null = null;
  let loading = true;
  let loadFailed = false;
  // Bumped when a preset rewrote the instance switches, so their card re-reads them.
  let switchesVersion = 0;

  async function load() {
    loading = true;
    loadFailed = false;
    try {
      policy = await PrivacyApi.getPolicy();
    } catch (error) {
      console.error('Failed to load the privacy policy:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  function applied(next: PrivacyPolicyAdmin) {
    policy = next;
    switchesVersion += 1;
  }

  onMount(() => {
    void load();
  });
</script>

<div class="policy-tab" data-testid="privacy-policy-tab">
  {#if loading}
    <SettingsSkeleton variant="rows" count={4} label={$t('common.loading')} />
  {:else if loadFailed || !policy}
    <p class="error" role="alert">{$t('privacyData.policy.loadError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else}
    <PresetPicker {policy} on:applied={(e) => applied(e.detail)} />

    {#key switchesVersion}
      <InstancePrivacyCard />
    {/key}

    <SettingsCard
      title={$t('privacyData.policy.title')}
      description={$t('privacyData.policy.intro')}
    >
      <PolicyFieldsForm
        {policy}
        fields={POLICY_FIELDS}
        formId="policy"
        on:saved={(e) => (policy = e.detail)}
      />
    </SettingsCard>

    <NoticeEditor />
  {/if}
</div>

<style>
  .policy-tab {
    display: flex;
    flex-direction: column;
    gap: var(--settings-card-gap);
  }

  .error {
    color: var(--error-text);
  }
</style>
