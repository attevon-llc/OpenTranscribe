<!--
  LiveStatusBar.svelte — the sticky session bar (plan 3.2).

  Recording dot, elapsed time, level meter, connection pill and the controls: pause scrolling
  (WCAG 2.2.2), read new lines aloud (opt in) and Stop. The bar shows state and emits
  intents; it starts nothing itself.
-->
<script lang="ts">
  import { createEventDispatcher, onDestroy } from 'svelte';
  import { t } from '$stores/app/locale';
  import Button from '$components/ui/Button.svelte';
  import LiveLevelMeter from '$components/live/LiveLevelMeter.svelte';
  import type { LiveEngineName } from '$lib/api/live';
  import { engineLabelKey } from '$lib/live/engineChoices';
  import { formatDuration } from '$lib/utils/formatting';
  import type { LivePhase } from '$stores/live/liveSession';

  export let phase: LivePhase;
  /** Engine kind the session resolved to (`parakeet`...), for the connection pill. */
  export let engine: string | null = null;
  export let latencyClass: 'low' | 'medium' | 'high' | null = null;
  export let afterSession = false;
  export let level = 0;
  /** Hard duration limit in seconds; the last five minutes turn the clock to a warning. */
  export let maxSeconds = 0;
  /** False while the user has scrolled away or pressed Pause scrolling. */
  export let following = true;
  export let readAloud = false;

  const dispatch = createEventDispatcher<{
    stop: void;
    togglefollow: void;
    togglereadaloud: void;
    opencaptions: void;
  }>();

  let startedAt = 0;
  let elapsed = 0;
  let timer: ReturnType<typeof setInterval> | null = null;

  const running = (p: LivePhase) => p === 'live' || p === 'recording_only';
  $: syncTimer(phase);

  function syncTimer(current: LivePhase) {
    if (running(current) && timer === null) {
      startedAt = Date.now() - elapsed * 1000;
      timer = setInterval(() => (elapsed = (Date.now() - startedAt) / 1000), 1000);
    } else if (!running(current) && current !== 'ending' && timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  }
  $: nearLimit = maxSeconds > 0 && maxSeconds - elapsed <= 300;
  $: stopping = phase === 'ending';

  onDestroy(() => {
    if (timer !== null) clearInterval(timer);
  });
</script>

<div class="bar" role="group" aria-label={$t('live.status.label')} data-testid="live-status-bar">
  <span class="rec" class:paused={phase === 'recording_only'}>
    <span class="dot" aria-hidden="true"></span>
    {$t('live.status.recording')}
  </span>

  <span class="elapsed" class:warn={nearLimit} aria-label={$t('live.status.elapsed')}>
    {formatDuration(elapsed)}
  </span>

  <LiveLevelMeter {level} />

  <span class="pill" data-testid="live-connection-pill">
    {#if phase === 'recording_only'}
      {$t('live.status.recordingOnly')}
    {:else if afterSession}
      {$t('live.status.transcriptAfterSession')}
    {:else if engine}
      {$t('live.status.connected', { engine: $t(engineLabelKey(engine as LiveEngineName)) })}
    {:else}
      {$t('live.state.connecting')}
    {/if}
    {#if latencyClass === 'high' && !afterSession}
      <span class="hint">{$t('live.engine.higherLatency')}</span>
    {/if}
  </span>

  <span class="actions">
    {#if !afterSession}
      <Button
        size="sm"
        variant="ghost"
        on:click={() => dispatch('opencaptions')}
        data-testid="live-captions-open"
      >
        {$t('live.captions.open')}
      </Button>
    {/if}
    <Button
      size="sm"
      variant="ghost"
      on:click={() => dispatch('togglefollow')}
      data-testid="live-follow-toggle"
    >
      {following ? $t('live.status.pause') : $t('live.status.resume')}
    </Button>
    <label class="aloud">
      <input type="checkbox" checked={readAloud} on:change={() => dispatch('togglereadaloud')} />
      {$t('live.status.readAloud')}
    </label>
    <Button
      size="sm"
      variant="danger"
      busy={stopping}
      on:click={() => dispatch('stop')}
      data-testid="live-stop"
    >
      {stopping ? $t('live.state.ending') : $t('live.stop')}
    </Button>
  </span>
</div>

<style>
  .bar {
    position: sticky;
    inset-block-start: 0;
    z-index: var(--z-sticky);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-2) var(--space-3);
    border-block-end: 1px solid var(--border-color);
    background: var(--surface-color);
  }
  .rec {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    color: var(--text-color);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
  }
  .dot {
    inline-size: var(--space-2-5);
    block-size: var(--space-2-5);
    border-radius: var(--radius-round);
    background: var(--error-color);
    animation: pulse 1s ease-in-out infinite;
  }
  .paused .dot {
    animation: none;
  }
  .elapsed {
    font-variant-numeric: tabular-nums;
    color: var(--text-color);
  }
  .elapsed.warn {
    color: var(--warning-text);
  }
  .pill {
    padding: var(--space-0-5) var(--space-2);
    border-radius: var(--radius-pill);
    background: var(--hover-color);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
  .hint {
    margin-inline-start: var(--space-1-5);
  }
  .actions {
    display: inline-flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    margin-inline-start: auto;
  }
  .aloud {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
  @keyframes pulse {
    50% {
      opacity: 0.35;
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .dot {
      animation: none;
    }
  }
</style>
