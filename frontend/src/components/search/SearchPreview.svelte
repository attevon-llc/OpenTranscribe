<script lang="ts">
  /**
   * The sticky preview player of the search page: owns which clip is loaded, its presigned URL
   * (and the refresher that renews it), and the lazily fetched player component. The page asks
   * it to `open`, `toggle` or `close` a clip and reads `activePreview` back to mark the card.
   */
  import { onDestroy, tick } from 'svelte';
  import { t } from '$stores/locale';
  import { searchStore } from '$stores/search/search';
  import { openPreviewMedia, speakerAtTime } from '$lib/mediaSearch/previewMedia';
  import type { PlayerHandle } from '$lib/player/types';

  interface PreviewRequest {
    fileUuid: string;
    title: string;
    startTime: number;
    speaker: string;
    contentType: string;
  }

  /** `playing` follows the real player (native play/pause; `ended` also reports pause). */
  export let activePreview: { fileUuid: string; startTime: number; playing: boolean } | null = null;

  let previewMediaUrl = '';
  let previewData: PreviewRequest | null = null;
  let previewPlayer: { getPlayer(): PlayerHandle | null } | null = null;
  // The player brings Video.js (about 56 KB gzip), so it is fetched with the first preview, in
  // parallel with that preview's stream URL, not with the page (issue #1327). The bundle gate
  // fails if it ever becomes a static import of this route again.
  type PreviewPlayerComponent =
    typeof import('$components/player/FloatingPreviewPlayer.svelte').default;
  let FloatingPreviewPlayer: PreviewPlayerComponent | null = null;
  let previewPlayerLoad: Promise<PreviewPlayerComponent | null> | null = null;
  // Each click bumps this; a stream-URL fetch that resolves after a newer click is dropped.
  let previewRequest = 0;
  let previewCurrentTime = 0;
  let previewCurrentSpeaker = '';
  let previewUrlRefresher: { stop: () => void } | null = null;

  /** The player component, loaded once; resolves null (and retries next time) if the fetch fails. */
  function loadPreviewPlayer(): Promise<PreviewPlayerComponent | null> {
    previewPlayerLoad ??= import('$components/player/FloatingPreviewPlayer.svelte').then(
      (m) => (FloatingPreviewPlayer = m.default),
      (err) => {
        console.error('Failed to load the preview player:', err);
        previewPlayerLoad = null;
        return null;
      }
    );
    return previewPlayerLoad;
  }

  function findSpeakerAtTime(time: number): string {
    if (!previewData) return '';
    // Find the matching file in results to get all occurrences
    const hit = $searchStore.results.find((r) => r.file_uuid === previewData!.fileUuid);
    if (!hit) return previewData.speaker || '';
    return speakerAtTime(hit.occurrences, time, previewData.speaker || '');
  }

  function stopRefresher() {
    if (previewUrlRefresher) {
      previewUrlRefresher.stop();
      previewUrlRefresher = null;
    }
  }

  /** Load and start the clip for a result card; a falsy `data` closes the preview. */
  export async function open(data: PreviewRequest | null | undefined) {
    if (!data) {
      close();
      return;
    }

    // Mark the new occurrence active right away (not playing yet), so the previous card
    // drops its pause state at the click rather than after the URL round trip.
    const request = ++previewRequest;
    activePreview = { fileUuid: data.fileUuid, startTime: data.startTime, playing: false };
    const playerLoad = loadPreviewPlayer();

    // Tear down existing preview to force full re-render
    previewData = null;
    await tick();

    // Stop any existing URL refresher
    stopRefresher();

    // Fetch presigned URL before rendering the media element
    let media: Awaited<ReturnType<typeof openPreviewMedia>>;
    try {
      media = await openPreviewMedia(data.fileUuid, (newUrl) => {
        previewMediaUrl = newUrl;
      });
    } catch (err) {
      console.error('Failed to get media stream URL:', err);
      if (request === previewRequest) activePreview = null;
      return;
    }
    if (request !== previewRequest) {
      // A newer click won while the URL was in flight: don't leave its refresher running.
      media.refresher.stop();
      return;
    }
    if (!(await playerLoad) || request !== previewRequest) {
      media.refresher.stop();
      if (request === previewRequest) activePreview = null;
      return;
    }
    previewMediaUrl = media.url;
    previewUrlRefresher = media.refresher;

    previewData = data;
    previewCurrentTime = data.startTime;
    previewCurrentSpeaker = data.speaker || '';
  }

  function setPlaying(playing: boolean) {
    if (activePreview && activePreview.playing !== playing) {
      activePreview = { ...activePreview, playing };
    }
  }

  /** The result card's control for the clip already loaded: pause it, or resume it. */
  export function togglePlayback() {
    const player = previewPlayer?.getPlayer();
    if (!player || !activePreview) return;
    if (activePreview.playing) {
      player.pause();
    } else {
      void player.play();
    }
  }

  function handleTimeUpdate(event: CustomEvent<{ currentTime: number }>) {
    previewCurrentTime = event.detail.currentTime;
    previewCurrentSpeaker = findSpeakerAtTime(previewCurrentTime);
  }

  export function close() {
    stopRefresher();
    previewRequest++;
    previewData = null;
    activePreview = null;
  }

  onDestroy(stopRefresher);
</script>

<!-- Sticky Floating Preview Player -->
{#if previewData && FloatingPreviewPlayer}
  <svelte:component
    this={FloatingPreviewPlayer}
    bind:this={previewPlayer}
    title={previewData.title}
    subtitle={previewCurrentSpeaker}
    currentTime={previewCurrentTime}
    jumpToFileId={previewData.fileUuid}
    jumpToTime={previewCurrentTime || previewData.startTime}
    closeTitle={$t('search.closePreview')}
    closeAriaLabel={$t('search.closePreviewAriaLabel')}
    mediaUrl={previewMediaUrl}
    contentType={previewData.contentType}
    startTime={previewData.startTime}
    fileId={previewData.fileUuid}
    autoplay={true}
    on:close={close}
    on:timeupdate={handleTimeUpdate}
    on:play={() => setPlaying(true)}
    on:pause={() => setPlaying(false)}
  />
{/if}
