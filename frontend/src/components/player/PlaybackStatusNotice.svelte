<script lang="ts">
  /**
   * What the player's transport is doing and how the file is served, as one line above the
   * picture (`lib/player/transport.ts` names the states). `components/player/PlayerStatusOverlay`
   * (live and media UX plan 5.7) draws the same states over the media area.
   */
  import { t } from '$stores/locale';
  import Spinner from '$components/ui/Spinner.svelte';
  import type { PlaybackMode } from '$lib/api/mediaUrl';
  import type { TransportState } from '$lib/player/transport';

  export let transport: TransportState = 'ready';
  export let playbackMode: PlaybackMode | null = null;

  /** Busy: the user asks to try again. */
  export let onRetry: () => void;
  /** Unavailable: the user asks for the original file. */
  export let onDownload: () => void;

  $: unavailable = transport === 'unavailable' || playbackMode === 'unavailable';
</script>

{#if transport === 'preparing'}
  <p class="playback-notice" role="status">
    <Spinner size="small" />
    {$t('videoPlayer.preparingPlayback')}
  </p>
{:else if transport === 'busy'}
  <div class="playback-notice" role="alert">
    <span>{$t('videoPlayer.playbackBusy')}</span>
    <button type="button" class="btn btn-secondary" on:click={onRetry}>
      {$t('common.retry')}
    </button>
  </div>
{:else if unavailable}
  <div class="playback-notice" role="alert">
    <span>{$t('videoPlayer.playbackUnavailable')}</span>
    <button type="button" class="btn btn-secondary" on:click={onDownload}>
      {$t('videoPlayer.downloadOriginal')}
    </button>
  </div>
{:else if playbackMode === 'transcoded'}
  <p class="playback-notice" role="status">{$t('videoPlayer.transcodedNotice')}</p>
{:else if playbackMode === 'audio_only'}
  <p class="playback-notice" role="status">{$t('videoPlayer.audioOnlyPreview')}</p>
{/if}

<style>
  .playback-notice {
    display: flex;
    align-items: center;
    justify-content: center;
    flex-wrap: wrap;
    gap: var(--space-2);
    margin: 0 0 var(--space-2);
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
    background: var(--background-color);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    text-align: center;
  }
</style>
