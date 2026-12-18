<script lang="ts">
  /**
   * Shown instead of the player while the redacted copy of a recording renders.
   *
   * An administrator's mask (`forced`) blocks playback until the copy is ready, so the only
   * action is to ask again. A reader's own opt-in lets them play the original instead, which
   * is the owner's audited reveal and is offered only to the owner by the server.
   */
  import { t } from '$stores/app/locale';
  import Spinner from '$components/ui/Spinner.svelte';

  export let forced = false;
  export let onRetry: () => void;
  export let onPlayOriginal: () => void;
</script>

<div class="media-preparing" role="status">
  <Spinner size="small" />
  <span>
    {$t(forced ? 'player.redaction.audioPreparing' : 'player.redaction.audioPreparingOptional')}
  </span>
  <button type="button" class="btn btn-secondary" on:click={onRetry}>
    {$t('common.retry')}
  </button>
  {#if !forced}
    <button type="button" class="btn btn-secondary" on:click={onPlayOriginal}>
      {$t('player.redaction.playOriginal')}
    </button>
  {/if}
</div>

<style>
  .media-preparing {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--space-3);
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
  }
</style>
