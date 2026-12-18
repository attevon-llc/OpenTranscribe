<!--
  LiveSpeakerChip.svelte — one speaker in the narrow strip (plan 3.4): the badge and talk time in
  one tappable chip. A dot marks a pending identity question. Pressing the chip opens that
  speaker's full card under the strip, where Confirm, Dismiss and "Name this speaker" live; the
  chip itself decides nothing.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/app/locale';
  import SpeakerBadge from '$components/transcriptCore/SpeakerBadge.svelte';
  import { formatDuration } from '$lib/utils/formatting';
  import type { SpeakerDisplay } from '$lib/live/speakerDisplay';
  import type { SpeakerChip } from '$lib/live/transcriptModel';

  export let chip: SpeakerChip;
  export let display: SpeakerDisplay;
  export let talkS = 0;
  export let speaking = false;
  export let ring = false;
  /** Whether this speaker's card is open under the strip. */
  export let expanded = false;
  /** Id of the card this chip opens. */
  export let controls: string;
  /** A suggestion or an unconfirmed identity is waiting for the user. */
  export let asking = false;

  const dispatch = createEventDispatcher<{ toggle: { speaker: number } }>();
</script>

<li class="item">
  <button
    type="button"
    class="chip"
    class:speaking
    aria-expanded={expanded}
    aria-controls={controls}
    data-testid="live-speaker-chip-{chip.speaker}"
    on:click={() => dispatch('toggle', { speaker: chip.speaker })}
  >
    <SpeakerBadge
      ordinal={chip.speaker}
      label={display.label}
      state={display.state}
      size="sm"
      {speaking}
      {ring}
    />
    <span class="time">{formatDuration(talkS)}</span>
    {#if asking}
      <span class="ask" data-testid="live-speaker-chip-asking">
        <span class="dot" aria-hidden="true"></span><span class="sr-only">
          {$t('live.speaker.chipAsking')}
        </span>
      </span>
    {/if}
  </button>
</li>

<style>
  .item {
    flex: none;
    list-style: none;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    padding: var(--space-1) var(--space-2);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-pill);
    background: var(--card-bg);
    color: var(--text-color);
    cursor: pointer;
  }
  .chip[aria-expanded='true'] {
    border-color: var(--primary-color);
  }
  .chip.speaking {
    outline: 2px solid var(--primary-color);
  }
  .time {
    color: var(--text-secondary);
    font-size: var(--font-size-xs);
    font-variant-numeric: tabular-nums;
  }
  .dot {
    display: block;
    inline-size: var(--space-2);
    block-size: var(--space-2);
    border-radius: var(--radius-pill);
    background: var(--primary-color);
  }
</style>
