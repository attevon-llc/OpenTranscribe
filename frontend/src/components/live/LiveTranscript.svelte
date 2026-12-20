<!--
  LiveTranscript.svelte — the live transcript log (plan 3.3).

  `role="log"` with `aria-live="off"`: the log role is implicitly polite, so the override is
  deliberate; it stops every block being read out. Opt-in reading goes through the announcer.
  The view follows the live edge until the user scrolls away; "Jump to live" brings it back.
  Blocks are keyed, so a settled block's DOM is never rebuilt.
-->
<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { t } from '$stores/locale';
  import LiveTurnBlock from '$components/live/LiveTurnBlock.svelte';
  import { createFollowScroll, type FollowScroll } from '$lib/transcriptCore/followScroll';
  import type { SpeakerDisplay } from '$lib/live/speakerDisplay';
  import type { TurnBlock } from '$lib/live/turnBlocks';

  export let blocks: readonly TurnBlock[];
  /** Resolved name and badge state per speaker number. */
  export let displays: ReadonlyMap<number, SpeakerDisplay>;
  export let generic: (speaker: number) => string;
  export let speaking: number | null = null;
  /** Speakers whose badge shows the relabel ring right now. */
  export let ringing: ReadonlySet<number> = new Set();
  export let gaps: readonly { from: number; to: number }[] = [];
  /** Exposed so the status bar's Pause scrolling button and the view's key handling share it. */
  export let follow: FollowScroll | null = null;
  export let following = true;

  let container: HTMLElement;
  let newCount = 0;
  let seenBlocks = 0;
  let unsubscribe: (() => void) | null = null;

  onMount(() => {
    follow = createFollowScroll({ container, mode: 'live' });
    unsubscribe = follow.state.subscribe((s) => {
      following = s.following;
      newCount = s.newCount;
    });
  });

  // A new block is a new committed line: tell the controller once it is in the DOM.
  $: noteLines(blocks.length);

  function noteLines(count: number) {
    if (follow && count > seenBlocks) queueMicrotask(() => follow?.lineAdded());
    seenBlocks = count;
  }

  onDestroy(() => {
    unsubscribe?.();
    follow?.destroy();
  });
</script>

<div class="wrap">
  <!-- A scrolling log is keyboard-focusable by the browser itself (scroll containers take focus
       natively), so it needs no tabindex (WCAG 2.1.1). -->
  <div
    class="log"
    role="log"
    aria-live="off"
    aria-label={$t('live.transcript.label')}
    bind:this={container}
    data-testid="live-transcript"
  >
    {#if blocks.length === 0}
      <p class="empty" data-testid="live-listening">{$t('live.transcript.listening')}</p>
    {/if}
    {#each blocks as block (block.key)}
      {@const display = block.speaker === null ? undefined : displays.get(block.speaker)}
      <LiveTurnBlock
        {block}
        label={display?.label ?? (block.speaker === null ? '' : generic(block.speaker))}
        badgeState={display?.state ?? 'generic'}
        speaking={block.speaker !== null && block.speaker === speaking}
        ring={block.speaker !== null && ringing.has(block.speaker)}
      />
      {#each gaps.filter((g) => g.from >= block.startS && g.from <= block.endS) as gap (gap.from)}
        <p class="gap" data-testid="live-gap">
          {$t('live.transcript.gap', { from: gap.from.toFixed(0), to: gap.to.toFixed(0) })}
        </p>
      {/each}
    {/each}
    <div class="edge" aria-hidden="true"></div>
  </div>

  {#if !following}
    <button type="button" class="jump" on:click={() => follow?.resume()} data-testid="live-jump">
      {$t('live.transcript.jumpToLive')}
      {#if newCount > 0}
        <span class="count">{$t('live.transcript.newLines', { count: newCount })}</span>
      {/if}
    </button>
  {/if}
</div>

<style>
  .wrap {
    position: relative;
    flex: 1;
    min-block-size: 0;
    display: flex;
    flex-direction: column;
  }
  .log {
    flex: 1;
    overflow-y: auto;
    padding: var(--space-3) var(--space-4);
  }
  .edge {
    /* The live edge keeps a quarter of the viewport empty below the last line. */
    block-size: 25vh;
  }
  .empty,
  .gap {
    margin: 0;
    color: var(--text-secondary);
  }
  .gap {
    padding-block: var(--space-2);
    border-block: 1px dashed var(--border-color);
    font-size: var(--font-size-sm);
  }
  .jump {
    position: absolute;
    inset-inline: 0;
    inset-block-end: var(--space-4);
    margin-inline: auto;
    inline-size: max-content;
    padding: var(--space-1-5) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-pill);
    background: var(--surface-color);
    color: var(--text-color);
    box-shadow: var(--shadow-md);
    cursor: pointer;
  }
  .count {
    margin-inline-start: var(--space-1-5);
    color: var(--text-secondary);
  }
</style>
