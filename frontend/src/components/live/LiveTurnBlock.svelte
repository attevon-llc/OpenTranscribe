<!--
  LiveTurnBlock.svelte — one speaker turn of the live transcript (plan 3.3).

  Committed text is ONE text node that only ever grows at its end (principle P1: committed text
  never moves); the unstable tail is a separate span that differs only in colour, so a word that
  commits changes colour and nothing reflows.
-->
<script lang="ts">
  import SpeakerBadge from '$components/transcriptCore/SpeakerBadge.svelte';
  import { formatDuration } from '$lib/utils/formatting';
  import type { BadgeState } from '$lib/live/speakerDisplay';
  import type { TurnBlock } from '$lib/live/turnBlocks';

  export let block: TurnBlock;
  export let label: string;
  export let badgeState: BadgeState = 'generic';
  export let speaking = false;
  /** Brief ring on the badge after a relabel. */
  export let ring = false;
</script>

<article class="block" data-block-key={block.key} data-settled={block.settled}>
  <header>
    <SpeakerBadge
      ordinal={block.speaker ?? 1}
      {label}
      state={block.speaker === null ? 'pending' : badgeState}
      size="sm"
      {speaking}
      {ring}
    />
    <time class="when">{formatDuration(block.startS)}</time>
  </header>
  <p class="text">
    <span class="committed">{block.committed}</span>{#if block.tail}<span class="tail">
        {block.committed ? ' ' : ''}{block.tail}
      </span>{/if}
  </p>
</article>

<style>
  .block {
    content-visibility: auto;
    contain-intrinsic-size: auto 96px;
    padding-block: var(--space-2);
  }
  header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin-block-end: var(--space-1);
  }
  .when {
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    font-variant-numeric: tabular-nums;
  }
  .text {
    margin: 0;
    max-inline-size: var(--measure-prose);
    color: var(--text-color);
    font-size: var(--font-size-body);
    line-height: var(--line-height-body);
  }
  .tail {
    color: var(--text-secondary);
  }
</style>
