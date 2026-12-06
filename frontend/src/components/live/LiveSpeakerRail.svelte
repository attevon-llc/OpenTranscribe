<!--
  LiveSpeakerRail.svelte — the speakers heard so far (plan 3.4): a rail beside the transcript
  on wide screens, a horizontally scrolling strip above it on narrow ones. Order is by number
  and never changes; the speaking speaker is highlighted, not moved.
-->
<script lang="ts">
  import { t } from '$stores/locale';
  import LiveSpeakerCard from '$components/live/LiveSpeakerCard.svelte';
  import type { SpeakerDisplay } from '$lib/live/speakerDisplay';
  import type { SpeakerChip } from '$lib/live/transcriptModel';

  export let chips: readonly SpeakerChip[];
  export let displays: ReadonlyMap<number, SpeakerDisplay>;
  export let names: ReadonlyMap<string, string>;
  export let talk: ReadonlyMap<number, number>;
  export let speaking: number | null = null;
  export let ringing: ReadonlySet<number> = new Set();
  export let generic: (speaker: number) => string;

  $: ordered = [...chips].sort((a, b) => a.speaker - b.speaker);
  $: total = [...talk.values()].reduce((a, b) => a + b, 0);
</script>

<aside class="rail" aria-label={$t('live.speaker.rail')} data-testid="live-speaker-rail">
  <ul>
    {#each ordered as chip (chip.speaker)}
      {@const profile = chip.suggestion?.profileUuid ?? chip.identity?.profileUuid ?? ''}
      <LiveSpeakerCard
        {chip}
        display={displays.get(chip.speaker) ?? { label: generic(chip.speaker), state: 'generic' }}
        candidateName={names.get(profile) ?? null}
        talkS={talk.get(chip.speaker) ?? 0}
        share={total > 0 ? (talk.get(chip.speaker) ?? 0) / total : 0}
        speaking={chip.speaker === speaking}
        ring={ringing.has(chip.speaker)}
        on:confirm
        on:dismiss
      />
    {/each}
  </ul>
</aside>

<style>
  ul {
    display: flex;
    flex-direction: row;
    gap: var(--space-2);
    margin: 0;
    padding: var(--space-2) var(--space-3);
    overflow-x: auto;
  }
  @media (min-width: 1024px) {
    .rail {
      flex: none;
      inline-size: 280px;
      overflow-y: auto;
      border-inline-start: 1px solid var(--border-color);
    }
    ul {
      flex-direction: column;
      overflow-x: visible;
    }
  }
</style>
