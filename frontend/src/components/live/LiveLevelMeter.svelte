<!--
  LiveLevelMeter.svelte — input level as five segments (plan 3.1, 3.2).

  Decoration only (`aria-hidden`): its accessible equivalent is the "microphone is silent"
  status message the view sends after 10 s without sound.
-->
<script lang="ts">
  /** Peak or RMS level, 0..1. */
  export let level = 0;

  const SEGMENTS = 5;
  // Speech sits well below full scale: a gentle curve makes five segments useful.
  $: lit = Math.min(SEGMENTS, Math.ceil(Math.sqrt(Math.max(0, level)) * SEGMENTS));
</script>

<span class="meter" aria-hidden="true" data-testid="live-level-meter" data-lit={lit}>
  {#each Array(SEGMENTS) as _, i (i)}
    <i class:on={i < lit}></i>
  {/each}
</span>

<style>
  .meter {
    display: inline-flex;
    align-items: flex-end;
    gap: var(--space-0-5);
    block-size: var(--space-4);
  }
  i {
    inline-size: var(--space-1);
    border-radius: var(--radius-xs);
    background: var(--border-color);
  }
  i:nth-child(1) {
    block-size: 20%;
  }
  i:nth-child(2) {
    block-size: 40%;
  }
  i:nth-child(3) {
    block-size: 60%;
  }
  i:nth-child(4) {
    block-size: 80%;
  }
  i:nth-child(5) {
    block-size: 100%;
  }
  i.on {
    background: var(--success-color);
  }
</style>
