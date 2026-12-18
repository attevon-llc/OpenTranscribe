<script lang="ts">
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { settingsModalStore } from '$stores/settings/settingsModalStore';
  import { toastStore } from '$stores/app/toast';
  import RangeSlider from '$components/ui/RangeSlider.svelte';
  import {
    getRedactionPolicy,
    updateRedactionPolicy,
    triggerRedactionReindex,
    type RedactionPolicy,
  } from '$lib/api/redactionSettings';

  let loading = true;
  let saving = false;
  let reindexing = false;
  let policy: RedactionPolicy | null = null;
  let original: RedactionPolicy | null = null;

  $: hasChanges = policy && original && JSON.stringify(policy) !== JSON.stringify(original);
  $: settingsModalStore.setDirty('redaction-policy', !!hasChanges);

  onMount(() => {
    void (async () => {
      try {
        const p = await getRedactionPolicy();
        policy = p;
        original = JSON.parse(JSON.stringify(p));
      } catch {
        toastStore.error($t('settings.redactionPolicy.loadError'));
      } finally {
        loading = false;
      }
    })();
  });

  async function save() {
    if (!policy) return;
    saving = true;
    try {
      const updated = await updateRedactionPolicy(policy);
      policy = updated;
      original = JSON.parse(JSON.stringify(updated));
      settingsModalStore.clearDirty('redaction-policy');
      toastStore.success($t('settings.redactionPolicy.saved'));
    } catch {
      toastStore.error($t('settings.redactionPolicy.saveError'));
    } finally {
      saving = false;
    }
  }

  async function reindex() {
    reindexing = true;
    try {
      const result = await triggerRedactionReindex(true);
      if (result.status === 'already_running') {
        toastStore.info($t('settings.redactionPolicy.reindexAlreadyRunning'));
      } else {
        toastStore.success($t('settings.redactionPolicy.reindexQueued'));
      }
    } catch {
      toastStore.error($t('settings.redactionPolicy.saveError'));
    } finally {
      reindexing = false;
    }
  }
</script>

<div class="redaction-policy-settings form-panel">
  {#if loading || !policy}
    <SettingsSkeleton variant="form" count={3} label={$t('common.loading')} />
  {:else}
    <div class="settings-form">
      <p class="intro-desc">{$t('settings.redactionPolicy.description')}</p>
      <p class="intro-desc scope-note">
        {$t(
          policy.force_mask_audio
            ? 'settings.contentRedaction.scopeNoteAudio'
            : 'settings.contentRedaction.scopeNote'
        )}
      </p>

      <SettingsCard title={$t('settings.redactionPolicy.forceCategoriesTitle')}>
        <p class="section-desc">{$t('settings.redactionPolicy.forceCategoriesDesc')}</p>

        <div class="setting-row">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-1"
              checked={policy.force_pii}
              onchange={(v) => {
                if (policy) policy.force_pii = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-1">
              {$t('settings.redactionPolicy.forcePii')}
            </label>
          </div>
        </div>
        <p class="field-desc">{$t('settings.redactionPolicy.forcePiiHelp')}</p>

        <div class="setting-row" style="margin-top: var(--space-3);">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-2"
              checked={policy.force_toxicity}
              onchange={(v) => {
                if (policy) policy.force_toxicity = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-2">
              {$t('settings.redactionPolicy.forceToxicity')}
            </label>
          </div>
        </div>
        {#if policy.force_toxicity}
          <div class="form-field">
            <RangeSlider
              id="force-tox"
              label={$t('settings.redactionPolicy.forceToxicityThreshold')}
              min={0}
              max={1}
              step={0.05}
              bind:value={policy.force_toxicity_threshold}
            />
          </div>
        {/if}

        <div class="setting-row" style="margin-top: var(--space-3);">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-3"
              checked={policy.force_profanity}
              onchange={(v) => {
                if (policy) policy.force_profanity = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-3">
              {$t('settings.redactionPolicy.forceProfanity')}
            </label>
          </div>
        </div>
      </SettingsCard>

      <SettingsCard title={$t('settings.redactionPolicy.mandatesTitle')}>
        <div class="setting-row">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-4"
              checked={policy.force_export_redacted}
              onchange={(v) => {
                if (policy) policy.force_export_redacted = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-4">
              {$t('settings.redactionPolicy.forceExportRedacted')}
            </label>
          </div>
        </div>
        <p class="field-desc">{$t('settings.redactionPolicy.forceExportRedactedHelp')}</p>

        <div class="setting-row" style="margin-top: var(--space-3);">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-5"
              checked={policy.force_redact_before_llm}
              onchange={(v) => {
                if (policy) policy.force_redact_before_llm = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-5">
              {$t('settings.redactionPolicy.forceRedactBeforeLlm')}
            </label>
          </div>
        </div>
        <p class="field-desc">{$t('settings.redactionPolicy.forceRedactBeforeLlmHelp')}</p>

        <div class="setting-row" style="margin-top: var(--space-3);">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-8"
              checked={policy.mask_pii_for_remote_llm}
              onchange={(v) => {
                if (policy) policy.mask_pii_for_remote_llm = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-8">
              {$t('settings.redactionPolicy.maskPiiForRemoteLlm')}
            </label>
          </div>
        </div>
        <p class="field-desc">{$t('settings.redactionPolicy.maskPiiForRemoteLlmHelp')}</p>

        <div class="setting-row" style="margin-top: var(--space-3);">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-7"
              checked={policy.force_mask_audio}
              onchange={(v) => {
                if (policy) policy.force_mask_audio = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-7">
              {$t('settings.redactionPolicy.forceMaskAudio')}
            </label>
          </div>
        </div>
        <p class="field-desc">{$t('settings.redactionPolicy.forceMaskAudioHelp')}</p>
      </SettingsCard>

      <SettingsCard title={$t('settings.redactionPolicy.enhancedTitle')}>
        <div class="setting-row">
          <div class="toggle-label">
            <Toggle
              id="redactionpolicysettings-toggle-6"
              checked={policy.pii_use_gliner}
              onchange={(v) => {
                if (policy) policy.pii_use_gliner = v;
              }}
            />
            <label class="toggle-text" for="redactionpolicysettings-toggle-6">
              {$t('settings.redactionPolicy.piiUseGliner')}
            </label>
          </div>
        </div>
        <p class="field-desc">{$t('settings.redactionPolicy.piiUseGlinerHelp')}</p>
      </SettingsCard>

      <SettingsCard title={$t('settings.redactionPolicy.maintenanceTitle')}>
        <p class="section-desc">{$t('settings.redactionPolicy.reindexHelp')}</p>
        <button class="btn btn-secondary" on:click={reindex} disabled={reindexing}>
          {reindexing ? $t('common.saving') : $t('settings.redactionPolicy.reindex')}
        </button>
      </SettingsCard>

      <div class="button-row">
        <button class="btn btn-primary" on:click={save} disabled={saving || !hasChanges}>
          {saving ? $t('common.saving') : $t('settings.redactionPolicy.save')}
        </button>
      </div>
    </div>
  {/if}
</div>

<style>
  .redaction-policy-settings {
    padding: var(--space-2) 0;
  }
  .scope-note {
    font-weight: var(--font-weight-medium);
  }

  .intro-desc {
    font-size: var(--settings-text-size);
    color: var(--text-secondary);
    margin: 0;
    line-height: 1.5;
  }
  .section-desc {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    margin: 0 0 var(--space-4) 0;
  }
  .setting-row {
    display: flex;
    align-items: center;
    gap: var(--space-4);
    flex-wrap: wrap;
  }
  .toggle-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    cursor: pointer;
    user-select: none;
  }
  .toggle-text {
    font-size: var(--settings-text-size);
    color: var(--text-color);
  }
</style>
