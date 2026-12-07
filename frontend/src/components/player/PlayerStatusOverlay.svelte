<script lang="ts">
  /**
   * What the media area says while playback is not simply playing the original: preparing,
   * busy, unavailable, and the two notices (audio only, transcoded). It covers the media area
   * only and never takes pointer events outside its own button, so the transcript, the
   * timeline and the player controls stay usable in every state; "busy" asks the host to retry
   * and "unavailable" asks it for the original file
   * (`v080_live_and_media_ux_plan.md` section 5.7). The state comes from `playerStatus.ts`.
   */
  import { createEventDispatcher, onDestroy } from 'svelte';
  import type { PlayerStatus } from '$lib/player/playerStatus';
  import { t } from '$stores/locale';
  import Spinner from '$components/ui/Spinner.svelte';

  export let status: PlayerStatus | null = null;
  /** Milliseconds of "preparing" before the longer explanation appears. */
  export let longAfterMs = 5000;

  const dispatch = createEventDispatcher<{ retry: void; download: void }>();

  const MESSAGE_KEY: Record<PlayerStatus, string> = {
    preparing: 'videoPlayer.preparingPlayback',
    busy: 'videoPlayer.playbackBusy',
    unavailable: 'videoPlayer.playbackUnavailable',
    audioOnly: 'videoPlayer.audioOnlyPreview',
    transcoded: 'videoPlayer.transcodedNotice',
  };

  let long = false;
  let timer: ReturnType<typeof setTimeout> | null = null;

  function clearTimer() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
  }

  // The long hint belongs to one stretch of "preparing"; leaving it resets the clock.
  function syncLongHint(current: PlayerStatus | null) {
    if (current === 'preparing') {
      if (timer === null && !long) timer = setTimeout(() => (long = true), longAfterMs);
    } else {
      clearTimer();
      long = false;
    }
  }

  $: syncLongHint(status);

  $: isNotice = status === 'audioOnly' || status === 'transcoded';

  onDestroy(clearTimer);
</script>

{#if status}
  <div class="status-overlay" class:notice={isNotice} role="status" data-status={status}>
    <div class="status-card">
      {#if status === 'preparing'}
        <Spinner size="medium" color="white" />
      {/if}
      <p class="status-text">{$t(MESSAGE_KEY[status])}</p>
      {#if status === 'preparing' && long}
        <p class="status-sub">{$t('videoPlayer.preparingPlaybackLong')}</p>
      {/if}
      {#if status === 'busy'}
        <button type="button" class="status-action" on:click={() => dispatch('retry')}>
          {$t('common.retry')}
        </button>
      {/if}
      {#if status === 'unavailable'}
        <button type="button" class="status-action" on:click={() => dispatch('download')}>
          {$t('videoPlayer.downloadOriginal')}
        </button>
      {/if}
    </div>
  </div>
{/if}

<style>
  .status-overlay {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    background: var(--player-scrim);
    color: var(--player-on-media);
    border-radius: var(--radius-lg);
    pointer-events: none;
    z-index: var(--z-sticky);
  }

  /* A notice leaves the picture and the controls clear: a strip along the top. */
  .status-overlay.notice {
    inset-block-end: auto;
    background: var(--player-scrim);
    border-radius: var(--radius-lg) var(--radius-lg) 0 0;
  }

  .status-card {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-4);
    text-align: center;
  }

  .status-text,
  .status-sub {
    margin: 0;
  }

  .status-text {
    font-size: var(--font-size-md);
  }

  .notice .status-text {
    font-size: var(--font-size-sm);
  }

  .status-sub {
    font-size: var(--font-size-sm);
    opacity: 0.85;
  }

  .status-action {
    pointer-events: auto;
    background: var(--primary-color);
    color: var(--text-on-solid);
    border: none;
    padding: var(--space-2) var(--space-4);
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: var(--font-size-md);
    text-decoration: none;
  }

  .status-action:hover {
    background: var(--primary-color-hover);
  }
</style>
