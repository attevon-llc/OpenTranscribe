<script lang="ts">
  /**
   * The file page's media: the player and, for a completed audio/video file, the waveform.
   * It keeps the playhead (`bind:currentTime`) and the transcript's active-segment highlight
   * in step, and performs the one-time `?t=` seek the page hands it as `initialSeekTime`.
   *
   * Under the player: the speaker timeline (click or arrow keys to hop between turns) and the
   * status overlay (`playerStatus.ts`) over the media area. A seek asked for while playback is
   * "preparing" waits and is applied when the stream is ready.
   *
   * The page owns the stream URL (it is resolved while the page is still loading, before this
   * component exists) and calls `seekToTime` / `updateSubtitles` through `bind:this`.
   */
  import { afterUpdate, createEventDispatcher, onDestroy } from 'svelte';
  import SpeakerTimeline from '$components/fileDetail/SpeakerTimeline.svelte';
  import PlayerStatusOverlay from '$components/player/PlayerStatusOverlay.svelte';
  import VideoPlayer from '$components/VideoPlayer.svelte';
  import WaveformPlayer from '$components/WaveformPlayer.svelte';
  import type { PlaybackDelivery, PlaybackMode } from '$lib/api/mediaUrl';
  import type { DownloadMode } from '$lib/fileDetail/downloadStream';
  import type { TransportState } from '$lib/player/transport';
  import { markActiveSegment, scrollToSegmentAtTime, type Schedule } from '$lib/fileDetail/segmentDom';
  import {
    fetchSpeakerTimeline,
    type SpeakerTimelineData,
  } from '$lib/fileDetail/speakerTimeline';
  import { playerStatus, type PlayerPlaybackMode } from '$lib/player/playerStatus';
  import type { MediaFileDetail } from '$lib/types/media';
  import { t } from '$stores/locale';

  export let file: MediaFileDetail & { duration_seconds?: number | null };
  export let videoUrl = '';
  export let streamContentType = '';
  export let playbackMode: PlaybackMode | null = null;
  export let delivery: PlaybackDelivery = 'progressive';
  /** What the stream is doing (preparing, busy, unavailable): the page sets it while it opens a session, `VideoPlayer` while hls.js runs. */
  export let transport: TransportState = 'ready';
  export let errorMessage = '';
  export let showOriginal = false;
  /** The page's cancellable `setTimeout` (`pageTimers.schedule`). */
  export let schedule: Schedule;
  export let currentTime = 0;
  /** The `?t=` deep-link time, consumed once (`initialSeekDone`); `null` when there is none. */
  export let initialSeekTime: number | null = null;
  /** Speaker names by uuid, for the timeline's labels and tooltips. */
  export let speakerNames: Record<string, string> = {};

  const dispatch = createEventDispatcher<{
    retry: void;
    initialSeekDone: void;
    download: { mode: DownloadMode };
  }>();

  let videoPlayerComponent: VideoPlayer | null = null;
  // True once the media element exists; the `?t=` seek waits for it.
  let playerInitialized = false;

  $: hasWaveform =
    !!file?.uuid &&
    (file.content_type?.startsWith('audio/') || file.content_type?.startsWith('video/')) &&
    file.status === 'completed';

  let timeline: SpeakerTimelineData | null = null;
  let timelineFileUuid = '';
  let timelineAbort: AbortController | null = null;
  // The latest seek asked for while playback was still preparing.
  let pendingSeek: number | null = null;

  $: status = playerStatus({ transport, playbackMode: playbackMode as PlayerPlaybackMode | null });
  $: if (transport !== 'preparing') flushPendingSeek();

  $: if (hasWaveform && file.uuid !== timelineFileUuid) void loadTimeline(file.uuid);

  async function loadTimeline(uuid: string) {
    timelineFileUuid = uuid;
    timelineAbort?.abort();
    timelineAbort = new AbortController();
    try {
      timeline = await fetchSpeakerTimeline(uuid, timelineAbort.signal);
    } catch {
      // The timeline is a navigation aid: without it the page is whole, just without the strip.
      timeline = null;
    }
  }

  onDestroy(() => timelineAbort?.abort());

  function speakerLabel(ordinal: number): string {
    const uuid = timeline?.speakers.find((speaker) => speaker.ordinal === ordinal)?.uuid;
    return (uuid && speakerNames[uuid]) || $t('speakerTimeline.speakerN', { n: ordinal });
  }

  // Until the shared speaker palette (`speakerVars`) is merged: ordinals cycle the 8 tones.
  const markColor = (ordinal: number) => `var(--speaker-${((ordinal - 1) % 8) + 1}-mark)`;

  function performSeek(time: number) {
    if (videoPlayerComponent && videoPlayerComponent.seekToTime) {
      videoPlayerComponent.seekToTime(time);
    } else {
      console.warn('VideoPlayer component not available for seeking');
    }
  }

  function flushPendingSeek() {
    if (pendingSeek === null) return;
    const target = pendingSeek;
    pendingSeek = null;
    performSeek(target);
  }

  function seekOrQueue(time: number) {
    if (transport === 'preparing') pendingSeek = time;
    else performSeek(time);
  }

  /** The media element, for the per-frame word clock. */
  export function getMedia(): HTMLMediaElement | null {
    return videoPlayerComponent?.getMedia?.() ?? null;
  }

  /** Seek with 0.5 s of lead-in, for context; `exact` (a clicked word) lands on the time itself. */
  export function seekToTime(time: number, exact = false) {
    seekOrQueue(exact ? time : Math.max(0, time - 0.5));
  }

  /** Re-fetch the server-built caption track. */
  export async function updateSubtitles() {
    await videoPlayerComponent?.updateSubtitles?.();
  }

  function initializePlayer() {
    if (playerInitialized || !videoUrl) return;
    // All player initialization is handled by VideoPlayer; this only notes the element exists.
    if (!document.querySelector('#player')) return;
    playerInitialized = true;
  }

  function handleTimeUpdate(event: CustomEvent<{ currentTime: number }>) {
    currentTime = event.detail.currentTime;
    markActiveSegment(file?.transcript_segments, currentTime);
  }

  // Initialize as soon as the element exists, with no sleep: one only delayed the `?t=`
  // seek that follows (#649).
  afterUpdate(() => {
    if (videoUrl && !playerInitialized && document.getElementById('player')) {
      initializePlayer();
    }
  });

  // And retry shortly after a new URL, in case the player renders late.
  $: if (videoUrl && !playerInitialized) {
    schedule(() => {
      if (!playerInitialized) initializePlayer();
    }, 200);
  }

  $: if (playerInitialized && videoPlayerComponent && initialSeekTime !== null) {
    seekFromDeepLink(initialSeekTime);
  }

  // `VideoPlayer.seekToTime` issues the seek before metadata arrives (#647), so this needs
  // no delay of its own.
  function seekFromDeepLink(targetTime: number) {
    dispatch('initialSeekDone');
    if (videoPlayerComponent && typeof videoPlayerComponent.seekToTime === 'function') {
      videoPlayerComponent.seekToTime(targetTime);
    } else {
      currentTime = targetTime;
    }
    scrollToSegmentAtTime(file?.transcript_segments, targetTime, schedule);
  }
</script>

<div class="player-frame" class:holding={!videoUrl && status !== null}>
  <VideoPlayer
    bind:this={videoPlayerComponent}
    {videoUrl}
    {streamContentType}
    {playbackMode}
    {delivery}
    bind:transport
    {file}
    {errorMessage}
    {showOriginal}
    on:retry={() => dispatch('retry')}
    on:reopen
    on:timeupdate={handleTimeUpdate}
  />
  <PlayerStatusOverlay
    {status}
    on:retry={() => dispatch('retry')}
    on:download={() =>
      dispatch('download', {
        mode: file?.content_type?.startsWith('video/') ? 'video_original' : 'audio_original',
      })}
  />
</div>

{#if timeline && timeline.turns.length > 0}
  <SpeakerTimeline
    {timeline}
    {currentTime}
    labelFor={speakerLabel}
    colorFor={markColor}
    on:seek={(event) => seekOrQueue(event.detail.time)}
  />
{/if}

<!-- Waveform visualization -->
{#if hasWaveform}
  <div class="waveform-section">
    <WaveformPlayer
      fileId={file.uuid}
      duration={file.duration_seconds || file.duration || 0}
      {currentTime}
      height={80}
      on:seek={(event) => seekToTime(event.detail.time)}
    />
  </div>
{/if}

<style>
  .player-frame {
    position: relative;
  }

  /* No picture yet (a session is still opening): the overlay needs room to say so. */
  .player-frame.holding {
    min-block-size: 12rem;
  }

  .waveform-section {
    inline-size: 100%;
  }
</style>
