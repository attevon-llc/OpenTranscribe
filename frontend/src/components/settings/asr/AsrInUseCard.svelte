<!--
  AsrInUseCard.svelte - "Transcribe with": which model transcribes this user's new uploads.

  One native select (one-of-many, often more than five choices: NN/g "Dropdowns: design
  guidelines") over this server's model and every saved provider configuration, own and shared.
  Choosing applies at once (set-active / clear-active); a refusal puts the select back and says
  why. Options carry the speaker/timing flags as one translated string (`optionWithFlags`); the
  chosen one repeats them as badges below with what they mean. Adding or editing providers is on
  the Cloud providers tab (`manage`).
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { ASRSettingsApi, type UserASRSettingsResponse } from '$lib/api/asrSettings';
  import { modelCapability, optionWithFlags } from '$lib/settings/asrCapabilities';
  import { changeMessages } from '$lib/settings/asrOutcome';
  import { announceChanges, failureText } from '$lib/settings/asrChangeToasts';
  import { PIPELINE_ISSUE_KEYS } from '$lib/settings/pipelineKeys';
  import type { AsrSettingsStore } from '$lib/settings/asrSettingsState';
  import { toastStore } from '$stores/app/toast';
  import { t } from '$stores/app/locale';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import CapabilityBadges from '$components/settings/CapabilityBadges.svelte';

  export let asr: AsrSettingsStore;
  /** An admin is not limited by the provider policy. */
  export let isAdmin = false;

  const dispatch = createEventDispatcher<{ manage: void }>();
  const LOCAL = '';

  let saving = false;
  let select: HTMLSelectElement | undefined;

  $: state = $asr;
  $: enabledIds = new Set(state.providers.map((p) => p.id));
  function blocked(config: UserASRSettingsResponse): boolean {
    return (
      config.is_active === false ||
      (!isAdmin && state.providers.length > 0 && !enabledIds.has(config.provider))
    );
  }
  $: current = state.usingLocalDefault ? LOCAL : state.activeConfigurationId ?? LOCAL;
  $: localName = state.localModelInfo?.display_name || state.activeLocalModel;
  $: localCapability = state.activeLocalModel
    ? modelCapability(state.providers, 'local', state.activeLocalModel)
    : null;
  $: activeSaved =
    [...state.configurations, ...state.sharedConfigurations].find(
      (c) => c.uuid === state.activeConfigurationId
    ) ?? null;
  $: inUse = state.usingLocalDefault
    ? state.isLite
      ? null
      : localCapability
    : activeSaved
      ? modelCapability(state.providers, activeSaved.provider, activeSaved.model_name)
      : null;

  function label(config: UserASRSettingsResponse): string {
    const name = `${config.name} · ${ASRSettingsApi.getProviderDisplayName(config.provider)} ${
      config.model_name
    }`;
    return optionWithFlags(
      name,
      modelCapability(state.providers, config.provider, config.model_name),
      $t
    );
  }

  async function choose(value: string) {
    if (value === current) return;
    saving = true;
    try {
      if (value === LOCAL) {
        const result = await ASRSettingsApi.clearActive();
        asr.update((s) => ({ ...s, activeConfigurationId: null, usingLocalDefault: true }));
        toastStore.success($t('settings.asrProvider.switchedToLocal'));
        announceChanges(changeMessages(result), $t);
      } else {
        const result = await ASRSettingsApi.setActive(value);
        asr.update((s) => ({ ...s, activeConfigurationId: value, usingLocalDefault: false }));
        const name = state.configurations.find((c) => c.uuid === value)?.name ?? '';
        toastStore.success(`${$t('settings.asrProvider.setActive')} — ${name}`);
        announceChanges(changeMessages(result), $t);
      }
    } catch (err: unknown) {
      const key =
        value === LOCAL
          ? 'settings.asrProvider.switchToLocalFailed'
          : 'settings.asrProvider.activateFailed';
      toastStore.error(failureText(err, key, $t), 5000);
      if (select) select.value = current;
    } finally {
      saving = false;
    }
  }
</script>

<SettingsCard
  title={$t('settings.asrProvider.inUse.title')}
  description={$t('settings.asrProvider.inUse.description')}
>
  <div class="in-use" data-testid="asr-in-use">
    <label class="sr-only" for="asr-in-use-select">{$t('settings.asrProvider.inUse.title')}</label>
    <select
      id="asr-in-use-select"
      bind:this={select}
      value={current}
      disabled={saving}
      on:change={(e) => choose(e.currentTarget.value)}
    >
      {#if state.isLite}
        {#if state.usingLocalDefault}
          <option value={LOCAL} disabled>{$t(PIPELINE_ISSUE_KEYS.local_asr_unavailable)}</option>
        {/if}
      {:else}
        <option value={LOCAL}>
          {optionWithFlags(
            $t('settings.asrProvider.inUse.local', { model: localName }),
            localCapability,
            $t
          )}
        </option>
      {/if}
      {#if state.configurations.length > 0}
        <optgroup label={$t('settings.asrProvider.inUse.yours')}>
          {#each state.configurations as config (config.uuid)}
            <option value={config.uuid} disabled={blocked(config)}>{label(config)}</option>
          {/each}
        </optgroup>
      {/if}
      {#if state.sharedConfigurations.length > 0}
        <optgroup label={$t('settings.asrProvider.sharedByOthers')}>
          {#each state.sharedConfigurations as config (config.uuid)}
            <option value={config.uuid} disabled={blocked(config)}>{label(config)}</option>
          {/each}
        </optgroup>
      {/if}
    </select>

    <div class="in-use-flags" data-testid="in-use-flags">
      {#if inUse}
        <CapabilityBadges
          returnsSpeakers={inUse.returnsSpeakers}
          timing={inUse.timing}
          local={state.usingLocalDefault}
          lite={state.isLite}
          explain
        />
      {/if}
      <div class="in-use-links">
        <details class="flags-legend">
          <summary>{$t('settings.asrProvider.legend.title')}</summary>
          <CapabilityBadges legend />
        </details>
        <button type="button" class="btn-link manage" on:click={() => dispatch('manage')}>
          {$t('settings.asrProvider.inUse.manage')}
        </button>
      </div>
    </div>
  </div>
</SettingsCard>

<style>
  .in-use {
    display: grid;
    gap: var(--settings-stack-gap);
  }

  .in-use-flags {
    display: grid;
    gap: var(--space-2);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .in-use-links {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    justify-content: space-between;
    gap: var(--space-2) var(--space-4);
  }

  .flags-legend summary,
  .manage {
    display: inline-flex;
    align-items: center;
    min-block-size: var(--target-min);
    color: var(--primary-on-surface);
    cursor: pointer;
  }

  .flags-legend summary {
    width: fit-content;
  }

  .manage {
    padding: 0;
    border: none;
    background: none;
    box-shadow: none;
    font-size: var(--settings-help-size);
  }
</style>
