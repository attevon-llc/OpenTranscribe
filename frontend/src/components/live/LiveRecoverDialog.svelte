<!--
  LiveRecoverDialog.svelte — shown when the socket was lost or the engine failed mid-session
  (plan 3.6). The browser kept recording, so the primary action uploads that recording to be
  transcribed in the normal way (`POST /api/live/sessions/{uuid}/recover`); the secondary one
  saves a copy to disk. Nothing the user said is lost.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Button from '$components/ui/Button.svelte';

  export let backup: Blob | null;
  export let uploading = false;
  /** Set when the upload itself failed: shown above the buttons. */
  export let uploadFailed = false;

  const dispatch = createEventDispatcher<{ upload: void; download: void; close: void }>();
</script>

<BaseModal isOpen={true} title={$t('live.recover.title')} role="alertdialog" size="sm" onClose={() => dispatch('close')}>
  <p>{$t('live.recover.body')}</p>
  {#if !backup}
    <p data-testid="live-recover-nobackup">{$t('live.recover.noBackup')}</p>
  {/if}
  {#if uploadFailed}
    <p class="failed" role="alert">{$t('live.recover.uploadFailed')}</p>
  {/if}
  <svelte:fragment slot="footer">
    <Button variant="secondary" disabled={!backup} on:click={() => dispatch('download')}>
      {$t('live.recover.download')}
    </Button>
    <Button variant="primary" disabled={!backup} busy={uploading} on:click={() => dispatch('upload')} data-testid="live-recover-upload">
      {$t('live.recover.upload')}
    </Button>
  </svelte:fragment>
</BaseModal>

<style>
  p {
    margin: 0 0 var(--space-3);
  }
  .failed {
    color: var(--error-text);
  }
</style>
