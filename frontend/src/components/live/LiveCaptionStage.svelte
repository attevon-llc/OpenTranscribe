<!--
  LiveCaptionStage.svelte — large-text captions for presenting to a room (plan section 4).

  A full-window overlay on a black stage (the dark theme tokens are applied to this subtree, so
  the speaker tones are the light ones that read on black). Two lines roll up (BBC s21.5), a new
  speaker starts a new line with their label in their tone, and the unstable tail sits at 80%
  opacity with no other change. The main transcript keeps running behind it, so the caption text
  is hidden from screen readers (the log announces nothing either); the controls stay reachable
  and Escape or Exit returns focus to the button that opened it.
-->
<script lang="ts">
  import { createEventDispatcher, onDestroy, onMount } from 'svelte';
  import { t } from '$stores/locale';
  import Button from '$components/ui/Button.svelte';
  import { escapeKey } from '$lib/actions/escapeKey';
  import { focusTrap } from '$lib/actions/focusTrap';
  import { captionLines, fitLineChars } from '$lib/live/captionLines';
  import {
    loadCaptionSize,
    saveCaptionSize,
    stepCaptionSize,
    type CaptionSize,
  } from '$lib/live/captionPrefs';
  import type { SpeakerDisplay } from '$lib/live/speakerDisplay';
  import type { TurnBlock } from '$lib/live/turnBlocks';
  import { speakerVars } from '$lib/transcriptCore/speakerPalette';

  export let blocks: readonly TurnBlock[];
  export let displays: ReadonlyMap<number, SpeakerDisplay>;
  export let generic: (speaker: number) => string;
  /** Between words: `' '`, or `''` for a language written without spaces. */
  export let joiner = ' ';

  const dispatch = createEventDispatcher<{ close: void }>();

  let stage: HTMLElement;
  let lineBox: HTMLElement;
  let size: CaptionSize = loadCaptionSize();
  let maxChars = fitLineChars(joiner, 0, 0);
  let resizer: ResizeObserver | null = null;
  let enteredFullscreen = false;

  const labelOf = (speaker: number | null): string =>
    speaker === null ? '' : displays.get(speaker)?.label ?? generic(speaker);

  $: lines = captionLines(blocks, {
    maxChars,
    maxLines: 2,
    joiner,
    prefixChars: (speaker) => (speaker === null ? 0 : Array.from(labelOf(speaker)).length + 2),
  });

  function measure() {
    if (!stage || !lineBox) return;
    const fontPx = Number.parseFloat(getComputedStyle(lineBox).fontSize);
    maxChars = fitLineChars(joiner, stage.clientWidth, fontPx);
  }

  function resize(direction: 1 | -1) {
    size = stepCaptionSize(size, direction);
    saveCaptionSize(size);
    // The font size changes on the next style pass; measure after it.
    queueMicrotask(measure);
  }

  function leaveFullscreen() {
    if (enteredFullscreen && document.fullscreenElement) void document.exitFullscreen();
  }

  function close() {
    leaveFullscreen();
    dispatch('close');
  }

  // Escape inside fullscreen is consumed by the browser, which exits fullscreen and fires this.
  function onFullscreenChange() {
    if (enteredFullscreen && !document.fullscreenElement) {
      enteredFullscreen = false;
      dispatch('close');
    }
  }

  onMount(() => {
    measure();
    if (typeof ResizeObserver !== 'undefined') {
      resizer = new ResizeObserver(measure);
      resizer.observe(stage);
    }
    document.addEventListener('fullscreenchange', onFullscreenChange);
    // The Fullscreen API needs a user gesture; opening the stage is one. A refusal is fine: the
    // overlay still fills the window.
    stage.requestFullscreen?.().then(
      () => (enteredFullscreen = true),
      () => undefined
    );
  });

  onDestroy(() => {
    resizer?.disconnect();
    if (typeof document !== 'undefined') {
      document.removeEventListener('fullscreenchange', onFullscreenChange);
      leaveFullscreen();
    }
  });
</script>

<div
  bind:this={stage}
  class="stage size-{size}"
  data-theme="dark"
  data-testid="live-caption-stage"
  role="dialog"
  aria-modal="true"
  aria-label={$t('live.captions.label')}
  use:focusTrap={{ enabled: true }}
  use:escapeKey={{ onEscape: close }}
>
  <div class="tools">
    <Button
      size="sm"
      variant="ghost"
      disabled={size === 1}
      on:click={() => resize(-1)}
      data-testid="live-captions-smaller"
    >
      {$t('live.captions.smaller')}
    </Button>
    <Button
      size="sm"
      variant="ghost"
      disabled={size === 3}
      on:click={() => resize(1)}
      data-testid="live-captions-larger"
    >
      {$t('live.captions.larger')}
    </Button>
    <Button size="sm" variant="secondary" on:click={close} data-testid="live-captions-exit">
      {$t('live.captions.exit')}
    </Button>
  </div>

  <div class="lines" bind:this={lineBox} aria-hidden="true">
    {#each lines as line (line.key)}
      {@const vars = speakerVars(line.speaker ?? 1)}
      <p class="line" style:--sp-text={vars['--sp-text']}>
        {#if line.showSpeaker && line.speaker !== null}<span class="who">
            {labelOf(line.speaker)}:
          </span>{/if}<span class="committed">{line.committed}</span>{#if line.tail}<span
            class="tail"
          >
            {line.committed ? joiner : ''}{line.tail}
          </span>{/if}
      </p>
    {/each}
  </div>
</div>

<style>
  .stage {
    position: fixed;
    inset: 0;
    z-index: var(--z-modal);
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    padding: var(--space-4);
    background: var(--player-scrim-solid);
    color: var(--player-on-media);
  }
  .size-1 {
    --caption-size: var(--caption-stage-size-1);
  }
  .size-2 {
    --caption-size: var(--caption-stage-size-2);
  }
  .size-3 {
    --caption-size: var(--caption-stage-size-3);
  }
  .tools {
    display: flex;
    gap: var(--space-2);
    justify-content: flex-end;
  }
  /* 10% inset from the bottom, left-justified (start, so it follows RTL). */
  .lines {
    max-inline-size: 68%;
    margin-block-end: max(var(--space-6), var(--space-caption-lift));
    font-size: var(--caption-size);
    line-height: 1.35;
    text-align: start;
  }
  .line {
    margin: 0;
    animation: roll-in 150ms ease-out;
  }
  .who {
    margin-inline-end: 0.4em;
    color: var(--sp-text);
    font-weight: var(--font-weight-semibold);
  }
  .tail {
    opacity: 0.8;
  }
  @keyframes roll-in {
    from {
      transform: translateY(0.4em);
      opacity: 0;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .line {
      animation: none;
    }
  }
</style>
