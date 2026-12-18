<!--
  LiveRecordingRecovery.svelte — the file page's offer to replace a live recording that is not
  whole (plan 9, owner decision O-4). The server says when it would accept the replacement
  (`recording.recoverable`): audio the engine could not save (holes, shown as silence) or an
  assembly that failed. The replacement is the browser's own recording of the session: the one
  this tab still holds from the session it just ran, or a copy the user saved to disk
  (`LiveRecoverDialog` offers the download). It replaces the recording and its transcript, so it
  asks first. While the server is still assembling the audio it shows the "being prepared" note
  instead (`LiveRecordingAssembling`): the file page has one mount for a live recording's state.
-->
<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/app/locale';
  import { liveSession } from '$stores/live/liveSession';
  import { toastStore } from '$stores/app/toast';
  import Banner from '$components/ui/Banner.svelte';
  import Button from '$components/ui/Button.svelte';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import LiveRecordingAssembling from '$components/live/LiveRecordingAssembling.svelte';
  import { describeLiveFailure, LiveApi, type LiveRecordingState } from '$lib/api/live';
  import { reportHoldRefusal } from '$lib/legalHold/refusal';

  export let recording: LiveRecordingState | null | undefined = null;

  const dispatch = createEventDispatcher<{ recovered: void }>();

  let candidate: Blob | null = null;
  let confirming = false;
  let busy = false;
  let errorKey = '';
  let picker: HTMLInputElement | undefined;

  $: offered =
    !!recording && recording.recoverable && recording.incomplete && !recording.assembling;
  $: kept =
    recording && $liveSession.session?.session_uuid === recording.session_uuid
      ? $liveSession.backup
      : null;
  $: missingSeconds =
    recording?.missing_s == null ? null : Math.max(1, Math.round(recording.missing_s));

  function ask(blob: Blob | null) {
    if (!blob) return;
    candidate = blob;
    errorKey = '';
    confirming = true;
  }

  function onPick(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    ask(input.files?.[0] ?? null);
    input.value = '';
  }

  function errorFor(status: number | null): string {
    if (status === 409) return 'liveRecording.errBusy';
    if (status === 400) return 'liveRecording.errNotAudio';
    return 'liveRecording.errGeneric';
  }

  async function replace() {
    if (!recording || !candidate || busy) return;
    busy = true;
    try {
      await LiveApi.recoverSession(recording.session_uuid, candidate);
      toastStore.success($t('liveRecording.done'));
      candidate = null;
      dispatch('recovered');
    } catch (error) {
      if (!reportHoldRefusal(error)) errorKey = errorFor(describeLiveFailure(error).status);
    } finally {
      busy = false;
    }
  }
</script>

<LiveRecordingAssembling {recording} />
{#if offered && recording}
  <Banner tone="warning" testid="live-recording-recovery">
    <p class="title">
      {recording.assembly_failed
        ? $t('liveRecording.failedTitle')
        : $t('liveRecording.incompleteTitle')}
    </p>
    {#if missingSeconds !== null}
      <p>{$t('liveRecording.missing', { seconds: missingSeconds })}</p>
    {:else if !recording.assembly_failed}
      <p>{$t('liveRecording.missingUnknown')}</p>
    {/if}
    <p>{$t('liveRecording.hint')}</p>
    {#if errorKey}<p class="failed" role="alert" data-testid="live-recording-error">
        {$t(errorKey)}
      </p>{/if}
    <div class="actions">
      {#if kept}
        <Button
          size="sm"
          variant="primary"
          disabled={busy}
          on:click={() => ask(kept)}
          data-testid="live-recording-use-browser"
        >
          {$t('liveRecording.useBrowserCopy')}
        </Button>
      {/if}
      <Button
        size="sm"
        variant={kept ? 'secondary' : 'primary'}
        disabled={busy}
        on:click={() => picker?.click()}
        data-testid="live-recording-choose"
      >
        {$t('liveRecording.chooseFile')}
      </Button>
      <input
        bind:this={picker}
        type="file"
        accept="audio/*,video/webm"
        hidden
        data-testid="live-recording-file"
        on:change={onPick}
      />
    </div>
  </Banner>
  <ConfirmationModal
    bind:isOpen={confirming}
    variant="danger"
    title={$t('liveRecording.confirmTitle')}
    message={$t('liveRecording.confirmMessage')}
    confirmText={$t('liveRecording.confirmAction')}
    on:confirm={replace}
    on:cancel={() => (candidate = null)}
  />
{/if}

<style>
  p {
    margin: 0;
  }
  p + p {
    margin-block-start: var(--space-1);
  }
  .title {
    font-weight: var(--font-weight-medium);
  }
  .failed {
    color: var(--error-text);
  }
  .actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    margin-block-start: var(--space-2);
  }
</style>
