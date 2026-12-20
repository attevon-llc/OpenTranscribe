<script lang="ts">
  /**
   * "Who spoke when", one 28 px canvas track under the player: a bar per turn in the speaker's
   * mark colour, overlapping turns stacked as sub-rows, and a playhead. Click seeks to a turn's
   * start. The track is one tab stop; while it has focus ArrowLeft/ArrowRight jump to the
   * previous/next turn (any speaker) and Home/End to the first/last, each announced politely
   * (WCAG 2.1.4: the keys exist only on focus). The tooltip is DOM; the canvas keeps a 2-hour
   * file's ~2,000 turns out of it. The data comes ready-made from the speaker-timeline endpoint.
   */
  import { createEventDispatcher, onMount } from 'svelte';
  import {
    assignRows,
    jumpTarget,
    turnIndexAt,
    type JumpKind,
    type SpeakerTimelineData,
  } from '$lib/fileDetail/speakerTimeline';
  import { formatDuration } from '$lib/utils/formatting';
  import { t } from '$stores/locale';

  export let timeline: SpeakerTimelineData;
  export let currentTime = 0;
  /** Display name for an ordinal. */
  export let labelFor: (ordinal: number) => string;
  /** CSS colour value (for example a `var(--…)`) of the mark colour for an ordinal. */
  export let colorFor: (ordinal: number) => string;

  const dispatch = createEventDispatcher<{ seek: { time: number } }>();

  const HEIGHT = 28;
  const MIN_BAR_PX = 1;
  const KEY_KINDS: Record<string, JumpKind> = {
    ArrowRight: 'next',
    ArrowLeft: 'prev',
    Home: 'first',
    End: 'last',
  };

  let canvas: HTMLCanvasElement;
  let width = 0;
  let announcement = '';
  let tooltip: { x: number; text: string } | null = null;

  $: turns = timeline.turns;
  $: layout = assignRows(turns);
  $: duration = Math.max(timeline.duration_s, turns.at(-1)?.[1] ?? 0, 1);
  $: if (canvas && width) draw(turns, layout, duration, currentTime, width);

  function timeAtX(clientX: number): number {
    const rect = canvas.getBoundingClientRect();
    return Math.min(duration, Math.max(0, ((clientX - rect.left) / rect.width) * duration));
  }

  function resolve(color: string): string {
    // A canvas cannot read `var(--…)`; let the browser resolve it on the element.
    canvas.style.color = color;
    return getComputedStyle(canvas).color;
  }

  function draw(
    list: typeof turns,
    rows: ReturnType<typeof assignRows>,
    total: number,
    now: number,
    cssWidth: number
  ) {
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(cssWidth * dpr);
    canvas.height = Math.round(HEIGHT * dpr);
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(dpr, dpr);
    const rowHeight = Math.max(2, Math.floor(HEIGHT / rows.count));
    const colors = new Map<number, string>();
    list.forEach(([start, end, ordinal], i) => {
      let fill = colors.get(ordinal);
      if (!fill) {
        fill = resolve(colorFor(ordinal));
        colors.set(ordinal, fill);
      }
      ctx.fillStyle = fill;
      const x = (start / total) * cssWidth;
      const w = Math.max(MIN_BAR_PX, ((end - start) / total) * cssWidth);
      ctx.fillRect(
        x,
        (rows.rows[i] ?? 0) * rowHeight,
        w,
        rows.count === 1 ? HEIGHT : rowHeight - 1
      );
    });
    canvas.style.color = '';
    ctx.fillStyle = getComputedStyle(canvas).getPropertyValue('--text-primary') || 'currentColor';
    ctx.fillRect((Math.min(now, total) / total) * cssWidth - 1, 0, 2, HEIGHT);
  }

  function seekTo(time: number) {
    dispatch('seek', { time });
  }

  function onClick(event: MouseEvent) {
    const index = turnIndexAt(turns, timeAtX(event.clientX));
    const turn = turns[index];
    if (turn) seekTo(turn[0]);
  }

  function onMove(event: MouseEvent) {
    const index = turnIndexAt(turns, timeAtX(event.clientX));
    const turn = turns[index];
    if (!turn) {
      tooltip = null;
      return;
    }
    const [start, end, ordinal] = turn;
    const rect = canvas.getBoundingClientRect();
    tooltip = {
      x: event.clientX - rect.left,
      text: $t('speakerTimeline.turnTooltip', {
        speaker: labelFor(ordinal),
        start: formatDuration(start),
        end: formatDuration(end),
      }),
    };
  }

  function onKeydown(event: KeyboardEvent) {
    const kind = KEY_KINDS[event.key];
    if (!kind || event.altKey || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    event.stopPropagation();
    const target = jumpTarget(turns, currentTime, kind);
    if (target === null) return;
    const turn = turns[turnIndexAt(turns, target)];
    seekTo(target);
    if (!turn) return;
    announcement = $t('speakerTimeline.jumpAnnounce', {
      speaker: labelFor(turn[2]),
      time: formatDuration(target),
    });
  }

  onMount(() => {
    const observer = new ResizeObserver(([entry]) => {
      if (entry) width = entry.contentRect.width;
    });
    observer.observe(canvas);
    return () => observer.disconnect();
  });
</script>

<!-- One keyboard-operable slider (WAI-ARIA slider): the arrow keys jump between turns, only on focus. -->
<div
  class="speaker-timeline"
  role="slider"
  tabindex="0"
  aria-valuemin={0}
  aria-valuemax={duration}
  aria-valuenow={Math.min(currentTime, duration)}
  aria-valuetext={formatDuration(currentTime)}
  aria-label={$t('speakerTimeline.label')}
  aria-describedby="speaker-timeline-hint"
  on:keydown={onKeydown}
>
  <canvas
    bind:this={canvas}
    class="track"
    style:block-size="{HEIGHT}px"
    on:click={onClick}
    on:mousemove={onMove}
    on:mouseleave={() => (tooltip = null)}
  ></canvas>
  {#if tooltip}
    <div class="tooltip" role="tooltip" style:inset-inline-start="{tooltip.x}px">
      {tooltip.text}
    </div>
  {/if}
  <span id="speaker-timeline-hint" class="sr-only">{$t('speakerTimeline.hint')}</span>
  <span class="sr-only" aria-live="polite">{announcement}</span>
</div>

<style>
  .speaker-timeline {
    position: relative;
    inline-size: 100%;
    /* The time axis reads left to right in every locale, like the player's sliders. */
    direction: ltr;
    border-radius: var(--radius-sm);
    background: var(--surface-color);
  }

  .speaker-timeline:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 2px;
  }

  .track {
    display: block;
    inline-size: 100%;
    cursor: pointer;
  }

  .tooltip {
    position: absolute;
    inset-block-end: 100%;
    transform: translateX(-50%);
    padding: var(--space-1) var(--space-2);
    border-radius: var(--radius-sm);
    background: var(--player-scrim-solid);
    color: var(--player-on-media);
    font-size: var(--font-size-sm);
    white-space: nowrap;
    pointer-events: none;
    z-index: var(--z-dropdown);
  }
</style>
