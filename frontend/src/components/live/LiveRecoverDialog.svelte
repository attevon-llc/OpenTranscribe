<!--
  LiveRecoverDialog.svelte — shown when the socket was lost or the engine failed mid-session
  (plan 3.6). The browser kept recording, so the primary action uploads that recording to be
  transcribed in the normal way (`POST /api/live/sessions/{uuid}/recover`); the secondary one
  saves a copy to disk. Nothing the user said is lost.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { resolve } from '$app/paths';
  import { t } from '$stores/app/locale';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Button from '$components/ui/Button.svelte';
  import type { RecoverOutcome } from '$lib/live/recoverBackup';
  import { failureCopy } from '$lib/live/failureCopy';
  import type { LiveFailure } from '$stores/live/liveSession';

  export let backup: Blob | null;
  export let uploading = false;
  /** What the last recover attempt came to; null until one finishes. */
  export let outcome: RecoverOutcome | null = null;
  /** What ended the session; its own title is shown, not a blanket "connection lost". */
  export let failure: LiveFailure | null = null;

  const dispatch = createEventDispatcher<{ upload: void; download: void; close: void }>();
</script>

<BaseModal
  isOpen={true}
  title={$t(failure ? failureCopy(failure).titleKey : 'live.recover.title')}
  role="alertdialog"
  size="sm"
  onClose={() => dispatch('close')}
>
  {#if failure?.kind === 'engine_error'}<p data-testid="live-recover-reason">
      {failure.message}
    </p>{/if}
  <p>{$t('live.recover.body')}</p>
  {#if !backup}
    <p data-testid="live-recover-nobackup">{$t('live.recover.noBackup')}</p>
  {/if}
  {#if backup && !outcome}
    <p class="hint">{$t('live.recover.auto')}</p>
  {/if}
  <!-- One polite region for every result, so a screen reader hears the outcome once. -->
  <div aria-live="polite" role="status" data-testid="live-recover-status">
    {#if outcome?.kind === 'recovered'}
      <p>{$t('live.recover.done')}</p>
      <a
        href={resolve('/files/[id]', { id: outcome.fileUuid })}
        data-testid="live-recover-file-link"
      >
        {$t('live.recover.openFile')}
      </a>
    {:else if outcome?.kind === 'fallback'}
      <p>{$t('live.recover.fallback')}</p>
    {:else if outcome?.kind === 'error'}
      <p class="failed" data-testid="live-recover-error">{$t(outcome.messageKey)}</p>
    {/if}
  </div>
  <svelte:fragment slot="footer">
    {#if outcome?.kind === 'recovered' || outcome?.kind === 'fallback'}
      <Button variant="primary" on:click={() => dispatch('close')} data-testid="live-recover-close">
        {$t('common.close')}
      </Button>
    {:else}
      <Button variant="secondary" disabled={!backup} on:click={() => dispatch('download')}>
        {$t('live.recover.download')}
      </Button>
      <Button
        variant="primary"
        disabled={!backup}
        busy={uploading}
        on:click={() => dispatch('upload')}
        data-testid="live-recover-upload"
      >
        {$t('live.recover.upload')}
      </Button>
    {/if}
  </svelte:fragment>
</BaseModal>

<style>
  p {
    margin: 0 0 var(--space-3);
  }
  .hint {
    color: var(--text-secondary);
  }
  a {
    color: var(--primary-on-surface);
  }
  .failed {
    color: var(--error-text);
  }
</style>
