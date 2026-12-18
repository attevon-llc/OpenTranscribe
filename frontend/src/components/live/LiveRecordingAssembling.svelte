<!--
  LiveRecordingAssembling.svelte — the file page's note that a live recording is still being
  made. The session is over and its transcript draft is saved (so the file already reads
  completed), but the server is still putting the audio together: there is nothing to play yet.
  The server says so with `recording.assembling`; the note disappears once the recording exists.
-->
<script lang="ts">
  import { t } from '$stores/app/locale';
  import Banner from '$components/ui/Banner.svelte';
  import type { LiveRecordingState } from '$lib/api/live';

  export let recording: LiveRecordingState | null | undefined = null;
</script>

{#if recording?.assembling}
  <Banner tone="info" testid="live-recording-assembling">
    <p class="title">{$t('liveRecording.assemblingTitle')}</p>
    <p>{$t('liveRecording.assemblingBody')}</p>
  </Banner>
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
</style>
