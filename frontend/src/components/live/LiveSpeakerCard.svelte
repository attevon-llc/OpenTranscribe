<!--
  LiveSpeakerCard.svelte — one speaker in the rail (plan 3.4, 3.5).

  Identity rules (principle P3, owner decision D17): a voiceprint match is only ever
  suggested here, with Confirm / Dismiss; the name appears in the transcript only for an
  identity the engine marked unconfirmed (name_unconfirmed policy) or the user confirmed.
  Nothing is applied without a click.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';
  import Button from '$components/ui/Button.svelte';
  import SpeakerBadge from '$components/transcriptCore/SpeakerBadge.svelte';
  import { formatDuration } from '$lib/utils/formatting';
  import type { SpeakerDisplay } from '$lib/live/speakerDisplay';
  import type { SpeakerChip } from '$lib/live/transcriptModel';

  export let chip: SpeakerChip;
  export let display: SpeakerDisplay;
  /** Name of the suggested or unconfirmed profile, when the API resolved it. */
  export let candidateName: string | null = null;
  export let talkS = 0;
  /** Share of all talk time, 0..1, for the thin bar. */
  export let share = 0;
  export let speaking = false;
  export let ring = false;

  const dispatch = createEventDispatcher<{
    confirm: { speaker: number; profileUuid: string };
    dismiss: { speaker: number; profileUuid: string };
  }>();

  $: suggestion = chip.suggestion;
  $: unconfirmed = chip.identity && !chip.identity.confirmed ? chip.identity : null;
  $: prompt = suggestion ?? unconfirmed;
  $: promptUuid = prompt?.profileUuid ?? '';
  $: band = suggestion?.band ?? null;
  $: percent = prompt ? Math.round(prompt.confidence * 100) : 0;
</script>

<li class="card" class:speaking data-testid="live-speaker-{chip.speaker}">
  <div class="head">
    <SpeakerBadge ordinal={chip.speaker} label={display.label} state={display.state} {speaking} {ring} />
    <span class="time">{formatDuration(talkS)}</span>
  </div>
  <div class="share" aria-hidden="true"><i style:inline-size="{Math.round(share * 100)}%"></i></div>

  {#if prompt && candidateName}
    <div class="identity" data-testid="live-identity-prompt">
      {#if suggestion}
        <p class="ask" title={$t('live.identity.confidence', { percent })}>
          {$t('live.identity.suggestion', { name: candidateName })}
          <span class="band">{band === 'high' ? $t('live.identity.bandHigh') : $t('live.identity.bandMedium')}</span>
        </p>
      {:else}
        <p class="ask" title={$t('live.identity.confidence', { percent })}>
          {$t('live.identity.unconfirmedAsk', { name: candidateName })}
        </p>
      {/if}
      <div class="buttons">
        <Button size="sm" variant="primary" on:click={() => dispatch('confirm', { speaker: chip.speaker, profileUuid: promptUuid })}>
          {$t('live.identity.confirm')}
        </Button>
        <Button size="sm" variant="ghost" on:click={() => dispatch('dismiss', { speaker: chip.speaker, profileUuid: promptUuid })}>
          {suggestion ? $t('live.identity.dismiss') : $t('live.identity.notThem', { name: candidateName })}
        </Button>
      </div>
    </div>
  {/if}
</li>

<style>
  .card {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
    padding: var(--space-2) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-bg);
    list-style: none;
  }
  .card.speaking {
    outline: 2px solid var(--primary-color);
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
  }
  .time {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    font-variant-numeric: tabular-nums;
  }
  .share {
    block-size: var(--space-1);
    border-radius: var(--radius-pill);
    background: var(--border-color);
  }
  .share i {
    display: block;
    block-size: 100%;
    border-radius: inherit;
    background: var(--primary-color);
  }
  .ask {
    margin: 0;
    color: var(--text-color);
    font-size: var(--font-size-sm);
  }
  .band {
    margin-inline-start: var(--space-1-5);
    color: var(--text-secondary);
  }
  .buttons {
    display: flex;
    gap: var(--space-2);
    margin-block-start: var(--space-1);
  }
</style>
