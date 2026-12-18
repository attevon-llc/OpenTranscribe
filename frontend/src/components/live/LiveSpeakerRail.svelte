<!--
  LiveSpeakerRail.svelte — the speakers heard so far (plan 3.4): full cards in a 280 px rail
  beside the transcript from 1024 px, and a strip of chips above it on narrower screens. Order
  is by number and never changes; the speaking speaker is highlighted, not moved. On a narrow
  screen pressing a chip opens that speaker's card under the strip, one at a time.
-->
<script lang="ts">
  import { onDestroy } from 'svelte';
  import { t } from '$stores/app/locale';
  import LiveSpeakerCard from '$components/live/LiveSpeakerCard.svelte';
  import LiveSpeakerChip from '$components/live/LiveSpeakerChip.svelte';
  import { watchWideRail } from '$lib/live/railLayout';
  import type { ProfileOption } from '$lib/live/profileSearch';
  import type { SpeakerDisplay } from '$lib/live/speakerDisplay';
  import type { SpeakerChip } from '$lib/live/transcriptModel';

  export let chips: readonly SpeakerChip[];
  export let displays: ReadonlyMap<number, SpeakerDisplay>;
  export let names: ReadonlyMap<string, string>;
  export let talk: ReadonlyMap<number, number>;
  export let speaking: number | null = null;
  export let ringing: ReadonlySet<number> = new Set();
  export let generic: (speaker: number) => string;
  /** The profiles "Name this speaker" can pick from. */
  export let profiles: readonly ProfileOption[] = [];

  let wide = true;
  let opened: number | null = null;

  $: ordered = [...chips].sort((a, b) => a.speaker - b.speaker);
  $: total = [...talk.values()].reduce((a, b) => a + b, 0);
  $: openChip = ordered.find((chip) => chip.speaker === opened) ?? null;

  const profileOf = (chip: SpeakerChip) =>
    chip.suggestion?.profileUuid ?? chip.identity?.profileUuid ?? '';
  const displayOf = (chip: SpeakerChip): SpeakerDisplay =>
    displays.get(chip.speaker) ?? { label: generic(chip.speaker), state: 'generic' };
  // The card only asks about a profile whose name is known (see LiveSpeakerCard).
  const asking = (chip: SpeakerChip) =>
    names.has(profileOf(chip)) && (chip.suggestion !== null || chip.identity?.confirmed === false);
  const toggle = (speaker: number) => (opened = opened === speaker ? null : speaker);

  // Reads the width now, so a narrow screen never paints the wide rail first.
  onDestroy(watchWideRail((isWide) => (wide = isWide)));
</script>

<aside class="rail" class:wide aria-label={$t('live.speaker.rail')} data-testid="live-speaker-rail">
  {#if wide}
    <ul class="cards">
      {#each ordered as chip (chip.speaker)}
        <LiveSpeakerCard
          {chip}
          display={displayOf(chip)}
          candidateName={names.get(profileOf(chip)) ?? null}
          talkS={talk.get(chip.speaker) ?? 0}
          share={total > 0 ? (talk.get(chip.speaker) ?? 0) / total : 0}
          speaking={chip.speaker === speaking}
          ring={ringing.has(chip.speaker)}
          {profiles}
          on:confirm
          on:dismiss
          on:name
        />
      {/each}
    </ul>
  {:else}
    <ul class="strip">
      {#each ordered as chip (chip.speaker)}
        <LiveSpeakerChip
          {chip}
          display={displayOf(chip)}
          talkS={talk.get(chip.speaker) ?? 0}
          speaking={chip.speaker === speaking}
          ring={ringing.has(chip.speaker)}
          expanded={chip.speaker === opened}
          asking={asking(chip)}
          controls="live-speaker-opened"
          on:toggle={(e) => toggle(e.detail.speaker)}
        />
      {/each}
    </ul>
    {#if openChip}
      <ul class="cards opened" id="live-speaker-opened">
        <LiveSpeakerCard
          chip={openChip}
          display={displayOf(openChip)}
          candidateName={names.get(profileOf(openChip)) ?? null}
          talkS={talk.get(openChip.speaker) ?? 0}
          share={total > 0 ? (talk.get(openChip.speaker) ?? 0) / total : 0}
          speaking={openChip.speaker === speaking}
          ring={ringing.has(openChip.speaker)}
          {profiles}
          on:confirm
          on:dismiss
          on:name
        />
      </ul>
    {/if}
  {/if}
</aside>

<style>
  ul {
    display: flex;
    gap: var(--space-2);
    margin: 0;
    padding: var(--space-2) var(--space-3);
  }
  .strip {
    flex-direction: row;
    overflow-x: auto;
  }
  .cards {
    flex-direction: column;
  }
  .opened {
    padding-block-start: 0;
  }
  .rail.wide {
    flex: none;
    inline-size: 280px;
    overflow-y: auto;
    border-inline-start: 1px solid var(--border-color);
  }
</style>
