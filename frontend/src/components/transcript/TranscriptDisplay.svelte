<script lang="ts">
  import { SvelteSet } from 'svelte/reactivity';
  import { supportSessionGate } from '$stores/supportAccess/supportSession';
  import type { Speaker } from '$lib/types/speaker';
  import { resolveGroupedSegments } from '$lib/transcript/resolveGroupedSegments';
  import { createEventDispatcher, onDestroy } from 'svelte';
  import TranscriptSearch from './TranscriptSearch.svelte';
  import FileMatchList from '$components/search/FileMatchList.svelte';
  import TranscriptSegmentList from './TranscriptSegmentList.svelte';
  import type { TranscriptSegment, TranscriptSourceFile } from '$lib/types/media';
  import { findNearestSegment } from '$lib/utils/scrollbarCalculations';
  import { toastStore } from '$stores/app/toast';
  import { type SearchMatch } from '$lib/utils/searchHighlight';
  import { updateSegmentSpeaker } from '$lib/api/transcripts';
  import { fetchWordTimings, type WordTimings } from '$lib/fileDetail/segmentWords';
  import { highlightWords, showUncertainWords } from '$lib/fileDetail/transcriptPrefs';
  import { patchSegmentInFile } from '$lib/fileDetail/segmentSync';
  import {
    assignmentPatch,
    orphanedSpeakerUuid,
    pickNewSpeaker,
    rollbackPatch,
  } from '$lib/fileDetail/segmentSpeaker';
  import { t } from '$stores/app/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import FrozenNote from '$components/legalHold/FrozenNote.svelte';
  import { fileFrozen } from '$lib/legalHold/fileHoldContext';
  import { reportHoldRefusal } from '$lib/legalHold/refusal';

  // Issue #748: the Export/Edit-speakers/Download row (`TranscriptActionsBar`) and the
  // speaker editor panel moved into the file-detail page's left column, and the download
  // SSE stream that row triggers moved with them into `$lib/fileDetail/downloadStream.ts`
  // (J5). This component is now just the search bar + the segment list.

  export let file: TranscriptSourceFile | null = null;
  export let savingTranscript: boolean = false;

  export let editingSegmentId: string | number | null = null;
  export let editingSegmentText: string = '';
  export let speakerList: Speaker[] = [];
  export let currentTime: number = 0;
  export let diarizationDisabled: boolean = false;
  /** The page's media element, for the active-word highlight. */
  export let media: HTMLMediaElement | null = null;
  /** The reader shows the unmasked transcript, so word offsets are fetched for that text. */
  export let showOriginal: boolean = false;
  /** Fill the height the parent gives (focus mode) instead of the list's own 600px cap. */
  export let fill: boolean = false;

  // Pagination props
  export let totalSegments: number = 0;
  export let hasMoreSegments: boolean = false;
  export let loadingMoreSegments: boolean = false;
  export let initialSearchQuery: string = '';

  const dispatch = createEventDispatcher();
  // A held file's transcript is read-only (legal-hold design notes); the note above says why.
  const frozen = fileFrozen();

  // Reactive transcript segments (passed to search + segment list children)
  $: transcriptSegments = (file?.transcript_segments || []) as TranscriptSegment[];

  // The backend owns grouping (fat backend, thin frontend); resolution against the flat
  // uuid-keyed segment list (the single representation, #352) is shared with the
  // search-result "view transcript" surface via `$lib/transcript/resolveGroupedSegments`
  // (issue #755) rather than duplicated here.
  $: groupedTranscriptSegments = resolveGroupedSegments(transcriptSegments, file?.grouped_segments);

  // Search functionality state
  let searchMatches: SearchMatch[] = [];
  let currentMatchIndex = -1;
  let searchQuery = '';

  let segmentListComponent: TranscriptSegmentList;
  let following = true;

  // Word timings (plan F-a/F-b) load once per file view, and again when the reader flips between
  // the masked and the original transcript. A segment edited later simply stops matching its words.
  let wordTimings: WordTimings | null = null;
  let wordsKey = '';
  let wordsRequest: AbortController | null = null;
  $: void loadWords(file?.uuid, showOriginal, $highlightWords || $showUncertainWords);

  async function loadWords(uuid: string | undefined, original: boolean, wanted: boolean) {
    const key = uuid && wanted ? `${uuid}|${original}` : '';
    if (key === wordsKey) return;
    wordsKey = key;
    wordsRequest?.abort();
    wordTimings = null;
    if (!uuid || !wanted) return;
    const request = new AbortController();
    wordsRequest = request;
    try {
      const timings = await fetchWordTimings({
        fileId: String(uuid),
        showOriginal: original,
        signal: request.signal,
      });
      if (!request.signal.aborted) wordTimings = timings;
    } catch (error) {
      if (!request.signal.aborted) console.warn('Word timings are unavailable:', error);
    }
  }

  onDestroy(() => wordsRequest?.abort());

  function handleSegmentClick(startTime: number) {
    dispatch('segmentClick', { startTime });
  }

  // Search event handlers
  function handleSearchResults(event: CustomEvent) {
    const { matches, currentMatch, query } = event.detail;
    searchMatches = matches;
    currentMatchIndex = currentMatch - 1; // Convert to 0-based index
    searchQuery = query;
  }

  function handleNavigateToMatch(event: CustomEvent) {
    const { match, segment, autoSeek } = event.detail;

    // Only seek if explicitly requested (e.g., user clicks on a segment)
    // Don't auto-seek when just navigating through search results
    if (autoSeek && match.type === 'text') {
      handleSegmentClick(segment.start_time);
    }

    // The scrolling and highlighting is handled by the search component
  }

  // Issue #748 §5.3: "Jump to current" scrolls the transcript to the segment under the
  // playhead and ONLY scrolls it — it must never also re-seek the player. The old
  // `ScrollbarIndicator` did both, which silently rewound playback by 0.5s on every click
  // (chased through `seekToPlayhead` -> `+page.svelte`'s `seekToTime`'s padding subtraction).
  // That whole chain is deleted; this handler talks straight to the segment list.
  function handleJumpToPlayhead() {
    const target = findNearestSegment(currentTime, transcriptSegments);
    if (target?.uuid != null) {
      segmentListComponent?.scrollToCurrentSegment(String(target.uuid));
    }
  }

  // Handle segment speaker change
  const updatingSegments = new SvelteSet<string>();

  async function handleSegmentSpeakerChange(
    event: CustomEvent<{ segmentUuid: string; speakerUuid: string; speaker?: Speaker }>
  ) {
    if (!file) return;
    const { segmentUuid, speakerUuid, speaker: createdSpeaker } = event.detail;

    // Prevent duplicate requests
    if (updatingSegments.has(segmentUuid)) {
      return;
    }

    updatingSegments.add(segmentUuid);

    // Find the segment in our local state
    const existingSegment = file.transcript_segments?.find(
      (s: TranscriptSegment) => s.uuid === segmentUuid
    );

    if (!existingSegment) {
      toastStore.error($t('transcript.segmentNotFound'));
      updatingSegments.delete(segmentUuid);
      return;
    }

    // Store original speaker for rollback and orphan detection
    const originalSpeaker = existingSegment.speaker;

    // Optimistic update — see pickNewSpeaker for why `createdSpeaker` is consulted.
    const newSpeaker = pickNewSpeaker(speakerUuid, speakerList, createdSpeaker);

    // `file` is bound, so these assignments reach the page — which is what makes the
    // grouped view (the thing actually rendered) pick them up.
    file = patchSegmentInFile(file, segmentUuid, assignmentPatch(newSpeaker));

    try {
      // Make API call
      const updatedSegment = await updateSegmentSpeaker(segmentUuid, speakerUuid);

      // Update with server response
      file = patchSegmentInFile(file, segmentUuid, updatedSegment);

      // The backend auto-deletes a speaker left with no segments, so sync the frontend:
      // the parent updates speakerList, which flows back down to this component and its
      // children (SpeakerMerge, etc.)
      const orphanedUuid = orphanedSpeakerUuid(file.transcript_segments ?? [], originalSpeaker);
      if (orphanedUuid) dispatch('speakerDeleted', { speakerUuid: orphanedUuid });

      // Notify parent to refresh analytics (backend refreshed them, frontend needs to fetch)
      dispatch('analyticsRefreshNeeded');

      toastStore.success($t('transcript.speakerAssignmentUpdated'));
    } catch (error: unknown) {
      console.error('Error updating segment speaker:', error);

      // Rollback on error
      file = patchSegmentInFile(
        file,
        segmentUuid,
        rollbackPatch(originalSpeaker, existingSegment.resolved_speaker_name)
      );

      if (!reportHoldRefusal(error)) {
        toastStore.error(getErrorMessage(error, $t('transcript.failedToUpdateSpeaker')));
      }
    } finally {
      updatingSegments.delete(segmentUuid);
    }
  }

  // Handle new speaker creation from dropdown
  function handleSpeakerCreated(event: CustomEvent) {
    const { speaker } = event.detail;
    if (speaker) {
      // Notify parent to refresh speakers - parent will reload from backend
      // which flows back down to this component and its children
      dispatch('speakerCreated', { speaker });
    }
  }
</script>

<section class="transcript-column" class:fill>
  {#if initialSearchQuery.trim() && file?.uuid}
    <!-- "Show all matches in this file" (#1076 SQ-P): every match, paged by cursor; keyed so a
         new file or query is a new list. -->
    {#key `${file.uuid}|${initialSearchQuery}`}
      <FileMatchList fileUuid={String(file.uuid)} query={initialSearchQuery} on:seekTo />
    {/key}
  {/if}
  <div class="transcript-header">
    <!-- Search component moved to header. Wrapped so its own `width: 100%` resolves
         against this shrinkable slot rather than crowding out the jump button below. -->
    <div class="search-slot">
      <TranscriptSearch
        {transcriptSegments}
        {speakerList}
        fileUuid={file?.uuid ?? ''}
        {hasMoreSegments}
        {loadingMoreSegments}
        initialQuery={initialSearchQuery}
        disabled={!file?.transcript_segments?.length}
        on:searchResults={handleSearchResults}
        on:navigateToMatch={handleNavigateToMatch}
        on:loadMore
      />
    </div>
    <!-- Issue #748 §5.3: always visible (not gated behind the collapsed find bar), since
         it replaces the always-visible ScrollbarIndicator minimap. Scrolls ONLY — see
         handleJumpToPlayhead's comment for why it must never re-seek the player. -->
    <button
      type="button"
      class="header-icon-button jump-to-playhead-button"
      on:click={handleJumpToPlayhead}
      disabled={!file?.transcript_segments?.length}
      title={$t('transcriptSearch.jumpToPlayheadTitle')}
      aria-label={$t('transcriptSearch.jumpToPlayheadAriaLabel')}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <line x1="2" x2="5" y1="12" y2="12"></line>
        <line x1="19" x2="22" y1="12" y2="12"></line>
        <line x1="12" x2="12" y1="2" y2="5"></line>
        <line x1="12" x2="12" y1="19" y2="22"></line>
        <circle cx="12" cy="12" r="7"></circle>
        <circle cx="12" cy="12" r="2" fill="currentColor"></circle>
      </svg>
    </button>
    <!-- WCAG 2.2.2: a visible way to stop and restart the auto-scroll for people who cannot
         scroll the region themselves. -->
    <button
      type="button"
      class="header-icon-button"
      aria-pressed={following}
      title={$t('transcriptView.followPlayback')}
      aria-label={$t('transcriptView.followPlayback')}
      on:click={() =>
        following ? segmentListComponent?.pauseFollow() : segmentListComponent?.resumeFollow()}
      disabled={!file?.transcript_segments?.length}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M12 4v12"></path>
        <path d="m7 11 5 5 5-5"></path>
        <path d="M5 20h14"></path>
      </svg>
    </button>
    <button
      type="button"
      class="header-icon-button"
      aria-pressed={$highlightWords}
      title={$t('transcriptView.highlightWords')}
      aria-label={$t('transcriptView.highlightWords')}
      on:click={() => highlightWords.set(!$highlightWords)}
      disabled={!file?.transcript_segments?.length}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M5 16 12 4l7 12"></path>
        <path d="M8 12h8"></path>
        <path d="M4 20h16"></path>
      </svg>
    </button>
    <button
      type="button"
      class="header-icon-button"
      aria-pressed={$showUncertainWords}
      title={$t('transcriptView.showUncertainWords')}
      aria-label={$t('transcriptView.showUncertainWords')}
      on:click={() => showUncertainWords.set(!$showUncertainWords)}
      disabled={!file?.transcript_segments?.length}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M5 16 12 4l7 12"></path>
        <path d="M4 20h16" stroke-dasharray="1 4"></path>
      </svg>
    </button>
  </div>

  {#if $frozen}
    <FrozenNote id="transcript-frozen-note" message={$t('holds.frozenTranscript')} />
  {/if}
  {#if file?.transcript_segments && file.transcript_segments.length > 0}
    <TranscriptSegmentList
      bind:this={segmentListComponent}
      {file}
      {fill}
      {currentTime}
      bind:following
      {media}
      {wordTimings}
      highlightWords={$highlightWords}
      showUncertainWords={$showUncertainWords}
      {groupedTranscriptSegments}
      {speakerList}
      {diarizationDisabled}
      editable={!$supportSessionGate.readOnly && !$frozen}
      {editingSegmentId}
      bind:editingSegmentText
      {savingTranscript}
      {searchQuery}
      {searchMatches}
      {currentMatchIndex}
      {totalSegments}
      {hasMoreSegments}
      {loadingMoreSegments}
      on:segmentClick
      on:editSegment
      on:saveSegment
      on:cancelEditSegment
      on:loadMore
      on:segmentSpeakerChange={handleSegmentSpeakerChange}
      on:speakerCreatedFromDropdown={handleSpeakerCreated}
      on:speakerUpdate
    />
  {:else if file?.status === 'completed'}
    <p>{$t('transcript.noTranscriptAvailable')}</p>
  {:else if file?.status === 'processing'}
    <p>{$t('transcript.transcriptGenerating')}</p>
  {:else}
    <p>{$t('transcript.transcriptNotAvailable')}</p>
  {/if}
</section>

<style>
  /* Reading progress bar - horizontal bar at top showing scroll position */
  .transcript-column {
    flex: 1;
    min-width: 0;
    position: relative; /* Enable positioning for external indicator */
  }

  .transcript-column.fill {
    display: flex;
    flex-direction: column;
    block-size: 100%;
    min-block-size: 0;
  }

  .transcript-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: var(--space-1-5);
    margin-bottom: var(--space-1-5);
    min-height: 32px;
  }

  .search-slot {
    flex: 1;
    min-width: 0;
  }

  .header-icon-button {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    padding: 0;
    background: none;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    cursor: pointer;
    flex-shrink: 0;
    transition:
      background var(--duration-fast) ease,
      color var(--duration-fast) ease;
  }

  .header-icon-button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .header-icon-button[aria-pressed='true']:not(:disabled) {
    border-color: var(--primary-color);
    color: var(--primary-on-surface);
  }

  .header-icon-button:hover:not(:disabled) {
    background: var(--button-hover);
    color: var(--text-color);
  }
</style>
