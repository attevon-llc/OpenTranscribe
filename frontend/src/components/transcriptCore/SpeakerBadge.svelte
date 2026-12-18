<script context="module" lang="ts">
  export type SpeakerBadgeState = 'generic' | 'confirmed' | 'unconfirmed' | 'pending';
  export type SpeakerBadgeSize = 'sm' | 'md';
</script>

<script lang="ts">
  import { t } from '$stores/app/locale';
  import { speakerVars } from '$lib/transcriptCore/speakerPalette';

  /** Order of first appearance, 1-based. Picks the colour; a rename never changes it. */
  export let ordinal: number;
  /** Already resolved: "Speaker 2" through `translateSpeakerLabel`, or a name. */
  export let label: string;
  export let state: SpeakerBadgeState = 'generic';
  export let size: SpeakerBadgeSize = 'md';
  /** Shows the voice glyph (a static ring under reduced motion). */
  export let speaking = false;
  /** The brief ring after a relabel. */
  export let ring = false;

  $: vars = speakerVars(ordinal);
  $: shown = state === 'pending' ? $t('live.speaker.identifying') : label;
</script>

<span
  class="speaker-badge size-{size} state-{state}"
  class:speaking
  class:ring
  style:--sp-fill={vars['--sp-fill']}
  style:--sp-mark={vars['--sp-mark']}
  style:--sp-text={vars['--sp-text']}
>
  {#if speaking}
    <span class="voice" aria-hidden="true"><i></i><i></i><i></i></span>
  {/if}
  <span class="label" class:unconfirmed={state === 'unconfirmed'}>{shown}</span>
  {#if state === 'unconfirmed'}
    <span class="tag">{$t('live.identity.unconfirmed')}</span>
  {/if}
</span>

<style>
  .speaker-badge {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    max-inline-size: 100%;
    padding-block: var(--space-0-5);
    padding-inline: var(--space-2) var(--space-2-5);
    border-inline-start: 3px solid var(--sp-mark);
    border-radius: var(--radius-sm);
    background: var(--sp-fill);
    color: var(--sp-text);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    line-height: 1.4;
  }
  .size-sm {
    padding-block: 0;
    font-size: var(--font-size-xs);
  }
  .state-pending {
    --sp-fill: var(--hover-color);
    --sp-mark: var(--control-border);
    --sp-text: var(--text-on-tint);
  }
  .label {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .label.unconfirmed {
    text-decoration: underline dotted;
    text-underline-offset: 3px;
  }
  .tag {
    flex: none;
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-regular);
  }
  .voice {
    display: inline-flex;
    align-items: flex-end;
    gap: var(--space-0-5);
    block-size: 0.9em;
  }
  .voice i {
    inline-size: 2px;
    block-size: 100%;
    border-radius: var(--radius-xs);
    background: var(--sp-mark);
    transform-origin: bottom;
    animation: speaker-voice 0.9s ease-in-out infinite;
  }
  .voice i:nth-child(2) {
    animation-delay: 0.15s;
  }
  .voice i:nth-child(3) {
    animation-delay: 0.3s;
  }
  /* An outline, not a box-shadow: it survives forced-colors mode and never reflows. */
  .ring {
    outline: 2px solid transparent;
    outline-offset: 2px;
    animation: speaker-ring 1.2s ease-out 1;
  }

  @keyframes speaker-voice {
    0%,
    100% {
      transform: scaleY(0.35);
    }
    50% {
      transform: scaleY(1);
    }
  }
  @keyframes speaker-ring {
    from {
      outline-color: var(--sp-mark);
    }
    to {
      outline-color: transparent;
    }
  }

  /* Motion is replaced by a static state (WCAG 2.3.3). */
  @media (prefers-reduced-motion: reduce) {
    .voice i,
    .ring {
      animation: none;
    }
    .voice i {
      transform: none;
    }
    .speaking,
    .ring {
      outline: 2px solid var(--sp-mark);
      outline-offset: 2px;
    }
  }
</style>
