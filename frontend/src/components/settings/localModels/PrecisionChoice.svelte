<!--
  PrecisionChoice.svelte - the weight precision an installed native Whisper model is served at.
  The options are the engine's (`entry.precisions`, the default first); nothing is hard-coded here.
  Choosing another one first shows its disclosure: the measured accuracy, speed and memory trade
  against the default, or that it was not measured (never a guessed number). Only a confirmed
  choice is dispatched; the library sends it.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import type { LocalModelEntry, PrecisionName, PrecisionOption } from '$lib/api/localModels';
  import { PRECISION_KEYS, formatMeasuredOn, signedNumber } from '$lib/settings/localModelView';
  import { t } from '$stores/app/locale';

  export let entry: LocalModelEntry;
  export let locale = 'en';
  /** An install or another change runs: the choice waits. */
  export let disabled = false;

  const dispatch = createEventDispatcher<{ choose: PrecisionName }>();

  /** The option whose disclosure is open, or null. */
  let asking: PrecisionOption | null = null;
  let select: HTMLSelectElement;

  $: options = entry.precisions ?? [];
  $: only = options.length === 1 ? options[0] : undefined;
  $: current = entry.precision ?? options[0]?.precision ?? null;
  $: selectId = `precision-${entry.id.replace(/[^a-zA-Z0-9_-]/g, '-')}`;

  function picked(event: Event) {
    const value = (event.currentTarget as HTMLSelectElement).value;
    // The select shows the served precision until the choice is confirmed.
    if (select) select.value = current ?? '';
    asking = options.find((o) => o.precision === value && o.precision !== current) ?? null;
  }

  function confirm() {
    const chosen = asking;
    asking = null;
    if (chosen) dispatch('choose', chosen.precision);
  }

  function num(value: number, digits: number) {
    return signedNumber(value, locale, digits);
  }
</script>

{#if entry.installed && options.length > 0}
  <div class="precision" data-testid="precision-{entry.id}">
    {#if only}
      <span class="single">
        {$t('settings.localModels.precision.label')}: {$t(PRECISION_KEYS[only.precision])}
      </span>
    {:else}
      <label for={selectId}>{$t('settings.localModels.precision.label')}</label>
      <select
        id={selectId}
        bind:this={select}
        value={current}
        {disabled}
        data-testid="precision-select-{entry.id}"
        on:change={picked}
      >
        {#each options as option (option.precision)}
          <option value={option.precision}>{$t(PRECISION_KEYS[option.precision])}</option>
        {/each}
      </select>
    {/if}
    {#if entry.precision_pending}
      <span class="pending" data-testid="precision-pending-{entry.id}">
        {$t('settings.localModels.precision.pending')}
      </span>
    {/if}
  </div>
{/if}

<BaseModal
  isOpen={asking !== null}
  title={asking
    ? $t('settings.localModels.precision.confirmTitle', {
        model: entry.display_name,
        precision: $t(PRECISION_KEYS[asking.precision]),
      })
    : ''}
  onClose={() => (asking = null)}
  size="sm"
  zIndex={1300}
  describedBy="precision-disclosure"
>
  {#if asking}
    <div id="precision-disclosure" data-testid="precision-disclosure">
      {#if asking.is_default}
        <p>{$t('settings.localModels.precision.isDefault')}</p>
      {:else if asking.trade}
        <p>{$t('settings.localModels.precision.measuredIntro')}</p>
        <ul class="trade">
          <li>
            {$t('settings.localModels.precision.wer', {
              delta: num(asking.trade.wer_delta_pp, 2),
              worst: num(asking.trade.worst_file_wer_delta_pp, 2),
            })}
          </li>
          <li>
            {$t('settings.localModels.precision.speed', {
              delta: num(asking.trade.speed_change_pct, 0),
            })}
          </li>
          <li>
            {$t('settings.localModels.precision.vram', {
              delta: num(asking.trade.vram_change_mib, 0),
            })}
          </li>
        </ul>
        <p class="source">
          {$t('settings.localModels.precision.measuredOn', {
            date: formatMeasuredOn(asking.trade.measured_on, locale),
            hardware: asking.trade.hardware,
          })}
          <bdi>{asking.trade.dataset}</bdi>
        </p>
      {:else}
        <p data-testid="precision-not-measured">
          {$t('settings.localModels.precision.notMeasured')}
        </p>
      {/if}
      <p>{$t('settings.localModels.precision.reversible')}</p>
    </div>
  {/if}

  <svelte:fragment slot="footer">
    <button
      type="button"
      class="btn btn-lg btn-secondary"
      data-testid="precision-cancel"
      on:click={() => (asking = null)}
    >
      {$t('settings.localModels.licence.cancel')}
    </button>
    <button
      type="button"
      class="btn btn-lg btn-primary"
      data-testid="precision-confirm"
      on:click={confirm}
    >
      {asking
        ? $t('settings.localModels.precision.use', {
            precision: $t(PRECISION_KEYS[asking.precision]),
          })
        : ''}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .precision {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    margin-top: var(--space-1);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
  .pending {
    color: var(--warning-text);
  }
  p {
    margin: 0 0 var(--space-3);
    color: var(--text-secondary);
    font-size: var(--settings-text-size);
    line-height: var(--line-height-snug);
  }
  .trade {
    margin: 0 0 var(--space-3);
    padding-inline-start: var(--space-4);
    color: var(--text-color);
  }
  .source {
    font-size: var(--settings-help-size);
  }
</style>
