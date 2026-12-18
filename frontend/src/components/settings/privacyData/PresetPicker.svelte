<!--
  PresetPicker.svelte — the three privacy presets (self-hosted default, US biometric, EU strict).

  A preset is a one-step way to write a set of settings, not a mode: after it is applied every
  value is an ordinary setting, and the card says "changed since applied" when any differs. The
  person always sees the server's diff first (`PresetDiffDialog`); applying sends that diff's
  digest back. Nothing here switches on automatic deletion of recordings or chats.
-->
<script lang="ts">
  import { createEventDispatcher, onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import PresetDiffDialog from './PresetDiffDialog.svelte';
  import {
    PrivacyApi,
    type PresetName,
    type PresetOut,
    type PrivacyPolicyAdmin,
  } from '$lib/api/privacy';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { resetEffectivePrivacy } from '$stores/privacy/privacyPolicy';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  /** The policy as last read; carries the preset applied so far. */
  export let policy: PrivacyPolicyAdmin;

  const dispatch = createEventDispatcher<{ applied: PrivacyPolicyAdmin }>();

  const LABEL: Record<PresetName, string> = {
    self_hosted_default: 'privacyData.preset.self_hosted_default.name',
    us_biometric: 'privacyData.preset.us_biometric.name',
    eu_strict: 'privacyData.preset.eu_strict.name',
  };
  const SUMMARY: Record<PresetName, string> = {
    self_hosted_default: 'privacyData.preset.self_hosted_default.summary',
    us_biometric: 'privacyData.preset.us_biometric.summary',
    eu_strict: 'privacyData.preset.eu_strict.summary',
  };

  let presets: PresetOut[] = [];
  let loading = true;
  let loadFailed = false;
  let previewing: PresetOut | null = null;
  let busy = false;
  let errorKey = '';

  async function load() {
    loading = true;
    loadFailed = false;
    try {
      presets = await PrivacyApi.listPresets();
    } catch (error) {
      console.error('Failed to load the privacy presets:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  async function apply() {
    if (!previewing || busy) return;
    busy = true;
    errorKey = '';
    try {
      const result = await PrivacyApi.applyPreset(previewing.name, previewing.diff_sha256);
      resetEffectivePrivacy();
      toastStore.success($t('privacyData.preset.applied', { count: result.changes.length }));
      previewing = null;
      dispatch('applied', result.policy);
      await load();
    } catch (error) {
      console.error('Failed to apply the privacy preset:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.error.saveFailed');
      // A moved setting means the diff on screen is stale: show the new one.
      await load();
      previewing = presets.find((p) => p.name === previewing?.name) ?? null;
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    void load();
  });
</script>

<SettingsCard title={$t('privacyData.preset.title')} description={$t('privacyData.preset.intro')}>
  {#if loading}
    <SettingsSkeleton variant="rows" count={3} label={$t('common.loading')} />
  {:else if loadFailed}
    <p class="error" role="alert">{$t('privacyData.preset.loadError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else}
    <div class="cards" data-testid="preset-cards">
      {#each presets as preset (preset.name)}
        <div class="card" data-testid="preset-{preset.name}">
          <div class="head">
            <h5>{$t(LABEL[preset.name])}</h5>
            {#if policy.preset?.name === preset.name}
              <Badge variant={policy.preset.changed_since_applied ? 'warning' : 'success'}>
                {policy.preset.changed_since_applied
                  ? $t('privacyData.preset.changedSince')
                  : $t('privacyData.preset.current')}
              </Badge>
            {/if}
          </div>
          <p>{$t(SUMMARY[preset.name])}</p>
          <button
            class="btn btn-secondary"
            type="button"
            data-testid="preset-preview-{preset.name}"
            on:click={() => {
              errorKey = '';
              previewing = preset;
            }}
          >
            {$t('privacyData.preset.preview')}
          </button>
        </div>
      {/each}
    </div>
  {/if}
</SettingsCard>

<PresetDiffDialog
  isOpen={previewing !== null}
  preset={previewing}
  presetLabel={previewing ? $t(LABEL[previewing.name]) : ''}
  {busy}
  {errorKey}
  onClose={() => (previewing = null)}
  onApply={apply}
/>

<style>
  .cards {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr));
    gap: var(--settings-card-gap);
  }

  .card {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-secondary);
  }

  .head {
    display: flex;
    gap: var(--space-2);
    align-items: center;
    justify-content: space-between;
  }

  h5 {
    margin: 0;
    font-size: var(--settings-item-title-size);
    font-weight: var(--font-weight-semibold);
  }

  p {
    margin: 0;
    flex: 1;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    line-height: var(--line-height-snug);
  }

  .card button {
    align-self: flex-start;
  }

  .error {
    color: var(--error-text);
  }
</style>
