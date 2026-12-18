<!--
  LiveEngineSelect.svelte — which live engine to use (plan 14.3).

  Auto plus the three engines, each with its latency class. An engine that cannot be picked is
  shown disabled with the reason and, where the user can fix it, a link to the model settings.
  The facts come from `GET /api/live/engines`; the rows from `$lib/live/engineChoices`.
-->
<script lang="ts">
  import { t } from '$stores/app/locale';
  import { settingsModalStore } from '$stores/settings/settingsModalStore';
  import type { LiveEngineChoice, LiveEngineInfo } from '$lib/api/live';
  import { disabledKey, engineLabelKey, engineRows, latencyKey } from '$lib/live/engineChoices';

  export let engines: readonly LiveEngineInfo[];
  export let language = 'auto';
  export let value: LiveEngineChoice = 'auto';
  /** The "why" for Auto, from the engine's `engine_reason`, once a session has told us. */
  export let autoReason = '';

  $: rows = engineRows(engines, language);
  // A choice that stopped being possible (the language changed) falls back to Auto.
  $: if (rows.find((row) => row.choice === value)?.disabled) value = 'auto';

  function openModelSettings() {
    settingsModalStore.open('transcription');
  }
</script>

<fieldset class="engine-select" data-testid="live-engine-select">
  <legend>{$t('live.setup.engine')}</legend>
  {#each rows as row (row.choice)}
    <label class="engine-row" class:disabled={row.disabled !== null}>
      <input
        type="radio"
        name="live-engine"
        value={row.choice}
        bind:group={value}
        disabled={row.disabled !== null}
        data-testid="live-engine-{row.choice}"
      />
      <span class="engine-text">
        <span class="engine-name">{$t(engineLabelKey(row.choice))}</span>
        {#if row.info}
          <span class="engine-meta">{$t(latencyKey(row.info.latency_class))}</span>
        {:else if autoReason}
          <span class="engine-meta">{autoReason}</span>
        {/if}
        {#if row.higherLatency && row.disabled === null}
          <span class="engine-note" data-testid="live-engine-latency-note">
            {$t('live.engine.higherLatency')}
          </span>
        {/if}
        {#if row.disabled}
          <span class="engine-note" data-testid="live-engine-reason-{row.choice}">
            {$t(disabledKey(row.disabled))}
          </span>
        {/if}
      </span>
    </label>
    {#if row.disabled === 'not_installed' || row.disabled === 'licence_needed'}
      {#if row.choice !== 'auto'}
        <button type="button" class="text-btn engine-link" on:click={openModelSettings}>
          {$t('live.engine.manageModels')}
        </button>
      {/if}
    {/if}
  {/each}
</fieldset>

<style>
  .engine-select {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin: 0;
    padding: 0;
    border: none;
  }
  legend {
    margin-block-end: var(--space-1-5);
    padding: 0;
    color: var(--text-color);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
  }
  .engine-row {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
    cursor: pointer;
  }
  .engine-row.disabled {
    cursor: default;
    opacity: 0.7;
  }
  .engine-text {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
  }
  .engine-name {
    color: var(--text-color);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
  }
  .engine-meta,
  .engine-note {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
  .engine-link {
    align-self: flex-start;
    margin-inline-start: var(--space-3);
  }
</style>
