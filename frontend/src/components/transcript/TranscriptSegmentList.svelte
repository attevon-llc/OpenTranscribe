<script lang="ts">
  import { SvelteMap, SvelteSet } from 'svelte/reactivity';
  import SanitizedHtml from '$components/ui/SanitizedHtml.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import type {
    GroupedSegmentView,
    TranscriptSegment,
    TranscriptSourceFile,
  } from '$lib/types/media';
  import type { Speaker } from '$lib/types/speaker';
  import { createEventDispatcher, onMount, onDestroy, tick } from 'svelte';
  import SegmentSpeakerDropdown from '$components/transcript/SegmentSpeakerDropdown.svelte';
  import SpeakerBadge from '$components/transcriptCore/SpeakerBadge.svelte';
  import SegmentWordTimingNote from './SegmentWordTimingNote.svelte';
  import { ordinalsForSpeakers, segmentSpeakerKey } from '$lib/transcriptCore/speakerPalette';
  import Spinner from '$components/ui/Spinner.svelte';
  import { highlightTextWithMatches, type SearchMatch } from '$lib/utils/searchHighlight';
  import {
    highlightClassifiedText,
    type MatchClassificationType,
  } from '$lib/transcript/matchClassification';
  import type { QueryMatchView } from '$lib/transcript/queryMatcher';
  import { formatClock } from '$lib/utils/formatting';
  import { t } from '$stores/locale';
  import { translateSpeakerLabel } from '$lib/i18n';
  import { fileFrozen } from '$lib/legalHold/fileHoldContext';
  import { demoMode } from '$stores/demo/demo';
  import { createFollowScroll, type FollowScroll } from '$lib/transcriptCore/followScroll';
  import {
    createRangesHighlighter,
    createWordHighlighter,
    type WordHighlighter,
  } from '$lib/transcriptCore/wordHighlight';
  import { wordIndexAtPoint } from '$lib/transcriptCore/wordPick';
  import type { WordTimings } from '$lib/fileDetail/segmentWords';
  import { createWordSync, type WordSync } from '$lib/fileDetail/wordSync';
  import {
    createUncertainWords,
    UNCERTAIN_WORD_HIGHLIGHT,
    type UncertainWords,
  } from '$lib/fileDetail/uncertainWords';

  export let file: TranscriptSourceFile | null = null;
  export let groupedTranscriptSegments: GroupedSegmentView[] = [];
  export let speakerList: Speaker[] = [];
  export let diarizationDisabled: boolean = false;
  export let editingSegmentId: string | number | null = null;
  export let editingSegmentText: string = '';
  export let savingTranscript: boolean = false;
  // Issue #755: this list is also the read-only renderer behind the consolidated
  // "view transcript" modal (file-detail AND search-result surfaces), which may be
  // opened by a viewer-only user. Defaults to false so a call site that forgets to
  // set it is read-only rather than editable (page.test.ts pins this default-deny
  // shape for the sibling FileActionButtons component).
  export let editable: boolean = false;
  /** Grow into the height the parent gives (focus mode) instead of the 600px cap. */
  export let fill: boolean = false;
  // A held file's segments are frozen (legal-hold design notes): Edit stays visible, disabled,
  // pointing at the note above the transcript that says why.
  const frozen = fileFrozen();

  // Search props
  export let searchQuery: string = '';
  // The server's parse of the results-page query; see `$lib/transcript/queryMatcher`.
  export let searchQueryMatch: QueryMatchView | null = null;
  export let searchMatches: SearchMatch[] = [];
  export let currentMatchIndex: number = -1;

  // Issue #755: keyword/semantic classification for the search-result "view transcript"
  // surface (server-ranked occurrences, not a live query — see $lib/transcript/matchClassification).
  // Keyed by segment uuid. When a segment has no entry, falls back to the ordinary
  // query-driven highlighting above — this is purely additive and does not touch that path.
  export let segmentClassification: Record<string, MatchClassificationType> = {};

  // `segment` here matches `GroupedSegmentView.segments: any[]` — the same open type every
  // other per-segment helper in this file (`getOriginalSegmentIndex`, `speakerMatchState`)
  // already accepts, since segments arrive from the backend's grouped-view resolution, not
  // a single narrow interface.
  //
  // Every reactive value this needs (`query`, `matches`, `currentIdx`, `classification`) is
  // taken as an EXPLICIT PARAMETER rather than read from the enclosing closure. Svelte's
  // compiler determines a template block's dependencies by statically scanning the
  // identifiers that appear directly in that block's markup expression — it does not follow
  // a called function into its body to see what reactive props/state it reads. The two call
  // sites below invoke this as `segmentHighlight(segment, searchQuery, searchMatches,
  // currentMatchIndex, segmentClassification)`, so those identifiers appear in the markup
  // expression itself and Svelte re-runs the block whenever any of them change. Before this
  // fix the call site was just `segmentHighlight(segment)`: the block's only visible
  // dependency was `segment`, so a new search query or a advancing `currentMatchIndex` never
  // re-rendered the segment text — the counter (driven by TranscriptSearch's own separate
  // reactive state) kept updating correctly while every `.segment-text` stayed frozen at
  // whatever it rendered on mount (escaped plain text, zero `.transcript-search-highlight`
  // spans). Regression from issue #755, which introduced this helper in place of the
  // literal `highlightTextWithMatches(...)` call the markup used to make directly.
  function segmentHighlight(
    segment: TranscriptSegment,
    query: string,
    matches: SearchMatch[],
    currentIdx: number,
    classification: Record<string, MatchClassificationType>,
    queryMatch: QueryMatchView | null
  ): string {
    const cls = classification[String(segment.uuid)];
    if (cls) {
      return highlightClassifiedText(segment.text, cls, query, queryMatch);
    }
    return highlightTextWithMatches(
      segment.text,
      query,
      getOriginalSegmentIndex(segment),
      matches,
      currentIdx
    );
  }

  /** The page's media element: the active word follows it frame by frame. */
  export let media: HTMLMediaElement | null = null;
  /** Word timings for the loaded segments; null until fetched (segment-level highlight only). */
  export let wordTimings: WordTimings | null = null;
  /** The "Highlight words" toggle. */
  export let highlightWords: boolean = true;
  /** The "Show uncertain words" toggle: a dotted underline under words scored below 0.5. */
  export let showUncertainWords: boolean = false;

  /** The playhead. The list scrolls to the active row when it changes, while `following`. */
  export let currentTime: number = 0;
  /** Whether the list is following playback; bind it to drive the header toggle. */
  export let following: boolean = true;

  // Pagination props
  export let totalSegments: number = 0;
  export let hasMoreSegments: boolean = false;
  export let loadingMoreSegments: boolean = false;

  const dispatch = createEventDispatcher();

  // Infinite scroll sentinel element
  let infiniteScrollSentinel: HTMLElement | null = null;
  let infiniteScrollObserver: IntersectionObserver | null = null;

  // Scroll progress tracking (reading progress bar)
  let scrollProgress: number = 0;
  let transcriptDisplayElement: HTMLElement | null = null;

  // Calculate loaded segments info
  $: loadedSegments = file?.transcript_segments?.length || 0;

  // Reading progress is measured in SEGMENT INDEX, not scroll offset, so the bar
  // reflects position in the whole transcript rather than in the loaded page.
  //
  // This used to run from an unthrottled `on:scroll` handler that, on every single
  // scroll event, did a `querySelectorAll('[data-seg-index]')` across the entire
  // list and then walked it reading `offsetTop` — an O(n) DOM query plus a forced
  // synchronous layout per event, on a list that holds thousands of segments.
  // An IntersectionObserver gets the same answer with no scroll handler, no DOM
  // query and no layout read: the browser tells us which segments are on screen
  // and the smallest index among them is the top one.
  // A SvelteSet costs nothing extra here: reactivity only tracks reads inside effects and
  // deriveds, and nothing in the markup reads this set.
  const visibleSegmentIndices = new SvelteSet<number>();
  let progressObserver: IntersectionObserver | null = null;

  function updateScrollProgress() {
    if (totalSegments === 0 || visibleSegmentIndices.size === 0) {
      scrollProgress = 0;
      return;
    }
    scrollProgress = Math.round((Math.min(...visibleSegmentIndices) / totalSegments) * 100);
  }

  function handleSegmentVisibility(entries: IntersectionObserverEntry[]) {
    for (const entry of entries) {
      const raw = (entry.target as HTMLElement).dataset.segIndex;
      if (raw === undefined) continue;
      const index = parseInt(raw, 10);
      if (Number.isNaN(index)) continue;
      if (entry.isIntersecting) {
        visibleSegmentIndices.add(index);
      } else {
        visibleSegmentIndices.delete(index);
      }
    }
    updateScrollProgress();
  }

  // Identifies the observed row set. Rebuilding is O(n) over the DOM, and
  // `groupedTranscriptSegments` is a fresh array on every `file` change — including
  // renames and text edits, which add no rows. Only rebuild when the rows actually
  // differ, or a rename on a 500-row transcript costs a full re-observe.
  let observedRowSignature = '';

  // Re-target the observer when the segment set changes (pagination appends rows).
  // O(n) once per data change instead of O(n) per scroll event.
  async function refreshProgressObserver() {
    if (typeof IntersectionObserver === 'undefined') return;

    const signature = `${groupedTranscriptSegments.length}:${groupKey(
      groupedTranscriptSegments[0] ?? {}
    )}:${groupKey(groupedTranscriptSegments[groupedTranscriptSegments.length - 1] ?? {})}`;
    if (signature === observedRowSignature && progressObserver) return;
    observedRowSignature = signature;

    await tick();
    if (!transcriptDisplayElement) return;

    if (progressObserver) {
      progressObserver.disconnect();
    } else {
      progressObserver = new IntersectionObserver(handleSegmentVisibility, {
        root: transcriptDisplayElement,
      });
    }
    visibleSegmentIndices.clear();
    transcriptDisplayElement
      .querySelectorAll('[data-seg-index]')
      .forEach((el) => progressObserver?.observe(el));
  }

  $: if (transcriptDisplayElement && groupedTranscriptSegments) {
    void refreshProgressObserver();
  }

  // A group renders as one row, so it needs a key that is stable across reorders and
  // appends. The first segment's uuid is both stable and unique — a segment belongs to
  // exactly one group. Keying overlap groups by `overlapGroupId` instead would collide
  // whenever two non-adjacent runs share an id, and a duplicate key takes down the
  // entire list at render time.
  function groupKey(group: {
    segments?: { uuid?: string | number }[];
    startSegmentIndex?: number;
  }): string {
    const uuid = group?.segments?.[0]?.uuid;
    return uuid != null ? `s:${uuid}` : `i:${group?.startSegmentIndex}`;
  }

  // Set up infinite scroll observer
  onMount(() => {
    if (typeof IntersectionObserver !== 'undefined') {
      infiniteScrollObserver = new IntersectionObserver(
        (entries) => {
          const entry = entries[0];
          if (entry?.isIntersecting && hasMoreSegments && !loadingMoreSegments) {
            dispatch('loadMore');
          }
        },
        { rootMargin: '200px' } // Trigger 200px before reaching the sentinel
      );
    }
  });

  // Active word (plan F-a): one Range over the existing text, moved every frame. It yields to a
  // search (its own highlight wins) and to an open editor.
  let highlighter: WordHighlighter | null = null;
  let wordSync: WordSync | null = null;

  $: if (media && transcriptDisplayElement && !wordSync)
    startWordSync(media, transcriptDisplayElement);
  $: wordSync?.refresh(highlightWords, searchQuery, editingSegmentId, wordTimings);

  function startWordSync(mediaElement: HTMLMediaElement, container: HTMLElement) {
    highlighter ??= createWordHighlighter();
    wordSync = createWordSync({
      media: mediaElement,
      container,
      segments: () => file?.transcript_segments ?? [],
      timings: () => wordTimings,
      enabled: () => highlightWords && !searchQuery.trim() && editingSegmentId === null,
      highlighter,
    });
  }

  // Uncertain words: ranges over the rendered text, redrawn once the DOM has caught up with a
  // change of switch, timings or loaded segments.
  let uncertain: UncertainWords | null = null;
  $: if (transcriptDisplayElement && !uncertain) {
    uncertain = createUncertainWords({
      container: transcriptDisplayElement,
      segments: () => file?.transcript_segments ?? [],
      timings: () => wordTimings,
      enabled: () => showUncertainWords,
      highlighter: createRangesHighlighter(UNCERTAIN_WORD_HIGHLIGHT),
    });
  }
  $: void redrawUncertain(showUncertainWords, wordTimings, file?.transcript_segments);

  async function redrawUncertain(..._inputs: readonly unknown[]) {
    await tick();
    uncertain?.refresh();
  }

  // Follow playback (plan 2.5): the active row sits one third down the list, a wheel, touch, key
  // or scrollbar drag detaches, and the resume pill (or a click on a row) attaches again.
  let follow: FollowScroll | null = null;
  let stopFollowState: (() => void) | null = null;
  let lastFollowed: HTMLElement | null = null;

  const activeSegmentElement = () =>
    transcriptDisplayElement?.querySelector<HTMLElement>('.active-segment') ?? null;

  $: if (transcriptDisplayElement && !follow) {
    follow = createFollowScroll({
      container: transcriptDisplayElement,
      mode: 'playback',
      getTarget: activeSegmentElement,
    });
    stopFollowState = follow.state.subscribe((state) => (following = state.following));
  }

  // The playhead moved: follow only when the active row changed, and never while the reader is
  // searching (the search scrolls) or editing a row.
  $: if (follow && !searchQuery.trim() && editingSegmentId === null) followPlayback(currentTime);

  function followPlayback(_time: number) {
    const row = activeSegmentElement();
    if (!row || row === lastFollowed) return;
    lastFollowed = row;
    follow?.follow(row);
  }

  export function resumeFollow(): void {
    follow?.resume();
  }

  export function pauseFollow(): void {
    follow?.pause();
  }

  onDestroy(() => {
    follow?.destroy();
    stopFollowState?.();
    wordSync?.destroy();
    uncertain?.destroy();
    highlighter?.destroy();
    if (infiniteScrollObserver) {
      infiniteScrollObserver.disconnect();
      infiniteScrollObserver = null;
    }
    if (progressObserver) {
      progressObserver.disconnect();
      progressObserver = null;
    }
  });

  // Observe the sentinel element when it's available
  $: if (infiniteScrollSentinel && infiniteScrollObserver) {
    infiniteScrollObserver.observe(infiniteScrollSentinel);
  }

  // Map segment uuid -> its index in file.transcript_segments. Search matches are
  // keyed by that flat index; when segments come from the backend `grouped_segments`
  // payload they are DIFFERENT object refs than `transcript_segments`, so a plain
  // `indexOf` returns -1 and highlights silently vanish. Look up by uuid instead.
  $: segmentIndexByUuid = (() => {
    const map = new SvelteMap<string | number, number>();
    (file?.transcript_segments || []).forEach((s: TranscriptSegment, i: number) => {
      if (s?.uuid != null) map.set(s.uuid, i);
    });
    return map;
  })();

  // Speaker colour is the ORDINAL of first appearance, never a hash of the name, so a rename
  // keeps the colour. The loaded segments are a prefix of the transcript in start order, so their
  // first-appearance order is the server's `speaker-timeline` ordinal for every speaker seen so far.
  $: speakerOrdinals = ordinalsForSpeakers(speakerList, file?.transcript_segments ?? []);
  const ordinalOf = (s: TranscriptSegment, ordinals: Map<string, number>) =>
    ordinals.get(segmentSpeakerKey(s) ?? '') ?? 1;

  // Helper to get original segment index for search highlighting
  function getOriginalSegmentIndex(segment: TranscriptSegment): number {
    if (segment?.uuid != null && segmentIndexByUuid.has(segment.uuid)) {
      return segmentIndexByUuid.get(segment.uuid) as number;
    }
    return file?.transcript_segments?.indexOf(segment) ?? -1;
  }

  // Issue #837 — a `type: 'speaker'` match was counted toward the total and
  // navigable (TranscriptSearch.svelte's computeMatches), but only `type: 'text'`
  // matches were ever highlighted (searchHighlight.ts's highlightTextWithMatches
  // filters on it), so the user could be told "3 of 12" and land on a speaker-name
  // match with nothing visibly marked. This resolves which speaker match (if any)
  // applies to a segment, so the speaker chip/label can carry the same
  // .search-match / .current-match treatment the transcript text already gets.
  //
  // `matches` and `currentIdx` are explicit parameters for the same reason as `segmentHighlight`
  // above: read from closure, Svelte never saw them as inputs to the `{@const}` that calls this,
  // so the chip kept its as-mounted (no-match) classes while the find bar counted speaker matches.
  function speakerMatchState(
    segment: TranscriptSegment,
    matches: SearchMatch[],
    currentIdx: number
  ): { highlighted: boolean; isCurrent: boolean } {
    if (!matches.length) return { highlighted: false, isCurrent: false };
    const originalIndex = getOriginalSegmentIndex(segment);
    const matchIdx = matches.findIndex(
      (m) => m.type === 'speaker' && m.segmentIndex === originalIndex
    );
    if (matchIdx === -1) return { highlighted: false, isCurrent: false };
    return { highlighted: true, isCurrent: matchIdx === currentIdx };
  }

  /**
   * Issue #748 §5.3 — replaces the deleted `ScrollbarIndicator`'s click handler. It used to
   * scroll AND dispatch `seekToPlayhead` up to the page, which re-seeked the player to
   * `currentTime - 0.5s` — a silent playback rewind on every click. This scrolls ONLY;
   * exported so the coordinator (`TranscriptDisplay`, wired to a "Jump to current" button on
   * the find-bar row) can call it directly without a round-trip through the video player.
   */
  export function scrollToCurrentSegment(uuid: string): void {
    const segmentElement = document.querySelector(`[data-segment-id="${uuid}"]`);
    if (!segmentElement) return;
    follow?.resume();
    // Between two segments there is no active row to go to, so the nearest one is shown.
    if (!activeSegmentElement()) {
      segmentElement.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
    }
    segmentElement.classList.add('highlight-flash');
    setTimeout(() => segmentElement.classList.remove('highlight-flash'), 1500);
  }

  /** The start of the word under a click inside the segment text, or null (segment-level seek). */
  function clickedWordStart(segment: TranscriptSegment, event?: MouseEvent): number | null {
    const root = (event?.target as Element | undefined)?.closest?.('.segment-text');
    const index = root && wordTimings?.indexFor(String(segment.uuid), segment.text);
    if (!root || !index || !event) return null;
    const word = wordIndexAtPoint(root, index, event.clientX, event.clientY);
    return word < 0 ? null : index.starts[word] ?? null;
  }

  function handleSegmentClick(segment: TranscriptSegment, event?: MouseEvent) {
    const wordStart = clickedWordStart(segment, event);
    dispatch(
      'segmentClick',
      wordStart === null ? { startTime: segment.start_time } : { startTime: wordStart, exact: true }
    );
    // The seek has already moved the active row (synchronously); go there and keep following.
    follow?.resume();
  }

  function editSegment(segment: TranscriptSegment) {
    dispatch('editSegment', { segment });
  }

  function saveSegment(segment: TranscriptSegment) {
    dispatch('saveSegment', { segment });
  }

  function cancelEditSegment() {
    dispatch('cancelEditSegment');
  }

  function handleSegmentSpeakerChange(event: CustomEvent) {
    dispatch('segmentSpeakerChange', event.detail);
  }

  function handleSpeakerCreated(event: CustomEvent) {
    dispatch('speakerCreatedFromDropdown', event.detail);
  }

  // Accepting an unconfirmed speaker suggestion from a segment's dropdown (#741).
  // Forwarded verbatim onto the same `speakerUpdate` contract the speaker editor
  // panel uses, so the route's validation / linked-profile confirmation / rename
  // propagation all run — rather than a second path doing the same job.
  function handleSpeakerUpdate(event: CustomEvent) {
    dispatch('speakerUpdate', event.detail);
  }
</script>

<div class="transcript-display-container" class:fill>
  <!-- Reading progress bar at top -->
  {#if totalSegments > 0}
    <div class="reading-progress-bar">
      <div class="reading-progress-fill" style="width: {scrollProgress}%"></div>
    </div>
  {/if}
  <div class="transcript-display" bind:this={transcriptDisplayElement}>
    {#snippet segmentBody(segment: TranscriptSegment)}
      {#if editable && editingSegmentId === segment.uuid}
        <div class="segment-edit-container">
          <div class="segment-time">
            {segment.display_timestamp ||
              segment.formatted_timestamp ||
              formatClock(segment.start_time)}
          </div>
          {#if !diarizationDisabled}
            {@const speakerMatch = speakerMatchState(segment, searchMatches, currentMatchIndex)}
            <div
              class="segment-speaker"
              class:search-match={speakerMatch.highlighted && !speakerMatch.isCurrent}
              class:current-match={speakerMatch.isCurrent}
            >
              <SpeakerBadge
                ordinal={ordinalOf(segment, speakerOrdinals)}
                label={translateSpeakerLabel(
                  segment.speaker?.display_name ||
                    segment.speaker?.name ||
                    segment.speaker_label ||
                    $t('fileDetail.unknownSpeaker')
                )}
                size="sm"
              />
            </div>
          {/if}
          <div class="segment-edit-input">
            <textarea bind:value={editingSegmentText} rows="3" class="segment-textarea"></textarea>
            <div class="segment-edit-actions">
              <button
                class="btn btn-secondary cancel-button"
                on:click={cancelEditSegment}
                title={$t('transcript.cancelSegmentTitle')}
              >
                {$t('common.cancel')}
              </button>
              <button
                class="btn btn-primary save-button"
                on:click={() => saveSegment(segment)}
                disabled={savingTranscript}
                title={$t('transcript.saveSegmentTitle')}
              >
                {savingTranscript ? $t('common.saving') : $t('common.save')}
              </button>
            </div>
          </div>
        </div>
      {:else}
        <div class="segment-row">
          <!-- Not a <button>: it holds the speaker control, and a button may not contain one
               (axe nested-interactive). The timestamp is the row's seek button; the click here
               is the same seek for a pointer anywhere in the row, word-level seek included. -->
          <div
            class="segment-content{diarizationDisabled ? ' monologue' : ''}"
            role="presentation"
            on:click={(e) => handleSegmentClick(segment, e)}
            title={$t('transcript.jumpToSegment')}
          >
            <button
              type="button"
              class="segment-time"
              on:click|stopPropagation={() => handleSegmentClick(segment)}
              title={$t('transcript.jumpToSegment')}
            >
              {segment.display_timestamp ||
                segment.formatted_timestamp ||
                formatClock(segment.start_time)}
            </button>
            {#if !diarizationDisabled}
              {@const speakerMatch = speakerMatchState(segment, searchMatches, currentMatchIndex)}
              <div class="segment-speaker-wrapper" role="presentation" on:click|stopPropagation>
                <SegmentSpeakerDropdown
                  {segment}
                  speakers={speakerList}
                  ordinals={speakerOrdinals}
                  mediaFileUuid={file?.uuid?.toString() || ''}
                  highlighted={speakerMatch.highlighted}
                  isCurrentMatch={speakerMatch.isCurrent}
                  readOnly={!editable}
                  ordinal={ordinalOf(segment, speakerOrdinals)}
                  on:change={handleSegmentSpeakerChange}
                  on:speakerCreated={handleSpeakerCreated}
                  on:speakerUpdate={handleSpeakerUpdate}
                />
              </div>
            {/if}
            <div
              class="segment-text"
              dir="auto"
              class:keyword-segment={segmentClassification[String(segment.uuid)] === 'keyword'}
              class:semantic-segment={segmentClassification[String(segment.uuid)] === 'semantic'}
            >
              <SanitizedHtml
                html={segmentHighlight(
                  segment,
                  searchQuery,
                  searchMatches,
                  currentMatchIndex,
                  segmentClassification,
                  searchQueryMatch
                )}
              />
              {#if segment.confidence !== undefined && segment.confidence !== null && segment.confidence < 0.7}
                <span
                  class="low-confidence-dot"
                  role="img"
                  aria-label={$t('transcript.segmentLowConfidence') +
                    ': ' +
                    Math.round(segment.confidence * 100) +
                    '%'}
                  title={$t('transcript.segmentLowConfidence') +
                    ': ' +
                    Math.round(segment.confidence * 100) +
                    '%'}
                >
                  <MenuIcon name="dot" size={8} />
                </span>
              {/if}
            </div>
            {#if wordTimings?.notRealigned(String(segment.uuid), segment.text)}
              <SegmentWordTimingNote />
            {/if}
          </div>
          {#if editable && !$demoMode && segment.redactions?.length}
            <!-- The editor would open on the mask, and saving it overwrites the original. -->
            <button class="edit-button" disabled title={$t('transcript.editMaskedDisabled')}>
              {$t('common.edit')}
            </button>
          {:else if editable && !$demoMode}
            <button
              class="edit-button"
              on:click|stopPropagation={() => editSegment(segment)}
              title={$t('transcript.editSegment')}
            >
              {$t('common.edit')}
            </button>
          {:else if $demoMode}
            <button class="edit-button" disabled title={$t('demo.readOnlyTooltip')}>
              {$t('common.edit')}
            </button>
          {:else if $frozen}
            <button
              class="edit-button"
              disabled
              title={$t('holds.frozenControl')}
              aria-describedby="transcript-frozen-note"
            >
              {$t('common.edit')}
            </button>
          {/if}
        </div>
      {/if}
    {/snippet}
    {#each groupedTranscriptSegments as group (groupKey(group))}
      {#if group.isOverlapGroup}
        <!-- Overlap Group Container -->
        <div
          class={diarizationDisabled ? '' : 'overlap-group'}
          data-overlap-group-id={group.overlapGroupId}
          data-seg-index={group.startSegmentIndex}
        >
          {#if !diarizationDisabled}
            <div class="overlap-indicator">
              <svg
                xmlns="http://www.w3.org/2000/svg"
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path>
                <circle cx="9" cy="7" r="4"></circle>
                <path d="M23 21v-2a4 4 0 0 0-3-3.87"></path>
                <path d="M16 3.13a4 4 0 0 1 0 7.75"></path>
              </svg>
              <span class="overlap-label">
                {$t('transcript.overlapIndicator', { count: group.segments.length })}
              </span>
              <span class="overlap-time">
                {formatClock(group.startTime)} - {formatClock(group.endTime)}
              </span>
            </div>
            <div class="overlap-connector"></div>
          {/if}
          {#each group.segments as segment, segIdx (segment.uuid)}
            <div
              class="transcript-segment{diarizationDisabled ? '' : ' in-overlap'}"
              class:first-in-overlap={!diarizationDisabled && segIdx === 0}
              class:last-in-overlap={!diarizationDisabled && segIdx === group.segments.length - 1}
              data-segment-id={segment.uuid}
            >
              {@render segmentBody(segment)}
            </div>
          {/each}
        </div>
      {:else}
        <!-- Regular Segment -->
        {@const segment = group.segments[0]}
        {#if segment}
          <div
            class="transcript-segment"
            data-segment-id={segment.uuid}
            data-seg-index={group.startSegmentIndex}
          >
            {@render segmentBody(segment)}
          </div>
        {/if}
      {/if}
    {/each}

    <!-- Infinite scroll sentinel and loading indicator -->
    {#if hasMoreSegments}
      <div class="infinite-scroll-sentinel" bind:this={infiniteScrollSentinel}>
        {#if loadingMoreSegments}
          <div class="loading-more-indicator">
            <Spinner size="small" />
            <span>{$t('transcript.loadingMoreSegments')}</span>
          </div>
        {/if}
      </div>
    {/if}
  </div>

  {#if !following}
    <button type="button" class="resume-follow" on:click={resumeFollow}>
      {$t('transcriptView.resumeFollow')}
    </button>
  {/if}

  <!-- Segments loaded info -->
  {#if totalSegments > 0 && loadedSegments < totalSegments}
    <div class="segments-loaded-info">
      <span class="segments-count">
        {$t('transcript.segmentsLoaded', { loaded: loadedSegments, total: totalSegments })}
      </span>
      {#if loadingMoreSegments}
        <span class="loading-indicator">
          <Spinner size="small" />
          {$t('common.loading')}
        </span>
      {/if}
    </div>
  {/if}

  <!-- Issue #748: the ScrollbarIndicator minimap was deleted (see scrollToCurrentSegment
       below) — its click both scrolled AND silently rewound playback by 0.5s. -->
</div>

<style>
  /* Reading progress bar - horizontal bar at top showing scroll position */
  .reading-progress-bar {
    position: sticky;
    top: 0;
    inset-inline: 0;
    height: 3px;
    background: var(--border-color);
    z-index: var(--z-sticky);
    border-radius: 0;
  }

  .reading-progress-fill {
    height: 100%;
    background: var(--primary-color);
    transition: width var(--duration-fast) ease-out;
    border-radius: 0;
  }

  /* Infinite scroll styles */
  .infinite-scroll-sentinel {
    min-height: 1px;
    padding: var(--space-2) 0;
  }

  .loading-more-indicator {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-2);
    padding: var(--space-4);
    color: var(--text-secondary);
    font-size: var(--font-size-md);
  }

  /* Segments loaded info bar */
  .segments-loaded-info {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-3);
    padding: var(--space-2) var(--space-4);
    background: var(--surface-secondary);
    border-top: 1px solid var(--border-color);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .segments-count {
    font-weight: var(--font-weight-medium);
  }

  .loading-indicator {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
  }

  .transcript-display-container {
    position: relative;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-color);
  }

  /* The pill sits over the bottom edge of the list, where live view puts "Jump to live". */
  .resume-follow {
    position: absolute;
    inset-block-end: var(--space-3);
    inset-inline: 0;
    margin-inline: auto;
    inline-size: fit-content;
    padding: var(--space-1-5) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background: var(--surface-color);
    box-shadow: var(--shadow-md);
    color: var(--primary-on-surface);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    z-index: var(--z-sticky);
  }

  .resume-follow:hover {
    background: var(--surface-secondary);
  }

  .transcript-display {
    max-height: 600px;
    overflow: hidden auto;
    position: relative;
  }

  .transcript-display-container.fill {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-block-size: 0;
  }

  .fill .transcript-display {
    flex: 1;
    max-height: none;
    min-block-size: 0;
  }

  .transcript-segment {
    border-bottom: 1px solid var(--border-light);
    /* Browser-native virtualization: skip rendering/layout/paint of off-screen rows.
       Unlike JS windowing, every segment stays in the DOM, so infinite-scroll, the
       scrollbar indicator, search-scroll-to, segment editing, and the highlight-flash
       all keep working unchanged. `auto` remembers each row's real rendered height,
       so the intrinsic-size estimate only affects never-yet-rendered far-offscreen rows.
       This is why $components/gallery/VirtualList.svelte is NOT reused here: it windows
       a fixed 44px row into a spacer-padded slice, which would evict off-screen segments
       from the DOM and break every one of those features (they all reach segments by
       `document.querySelector('[data-segment-id=…]')`). Variable-height rows — wrapped
       text, multi-segment overlap groups, the expanded edit textarea — rule it out too. */
    content-visibility: auto;
    contain-intrinsic-size: auto 56px;
  }

  .transcript-segment:last-child {
    border-bottom: none;
  }

  .segment-row {
    display: flex;
    align-items: stretch;
    min-width: 0; /* Allow flex container to shrink */
    width: 100%;
  }

  .segment-content {
    flex: 1 1 0; /* Allow shrinking below content size */
    display: grid;
    grid-template-columns: auto auto minmax(0, 1fr); /* minmax(0, 1fr) allows column to shrink */
    gap: var(--space-3);
    align-items: start;
    padding: var(--space-2) var(--space-3);
    background: none;
    border: none;
    text-align: start;
    cursor: pointer;
    transition: all var(--duration-base) ease;
    border-radius: var(--radius-sm);
    margin: var(--space-0-5) var(--space-1);
    min-width: 0; /* Allow grid to shrink */
    max-width: 100%;
    overflow: hidden;
    /* The row was a <button> until the nested-interactive fix. These keep what the element
       and the global `button` rule gave it, so the row looks and behaves as it did. */
    box-sizing: border-box;
    color: var(--text-color);
    font-weight: var(--font-weight-medium);
    line-height: normal;
    user-select: none;
  }

  /* The shadows the global `button` rules drew, at those rules' specificity ((0,1,1) at rest,
     (0,2,1) on hover): the file page's own row rules sit between the two and must keep
     winning and losing exactly as before. */
  div:where(.segment-content) {
    box-shadow: var(--shadow-md);
  }

  div:where(.segment-content):hover {
    box-shadow: var(--shadow-hover);
  }

  .segment-content.monologue {
    grid-template-columns: auto minmax(0, 1fr);
  }

  .segment-speaker-wrapper {
    display: flex;
    align-items: center;
    min-width: fit-content;
  }

  .segment-content:hover {
    background: rgba(var(--accent-rgb), 0.08);
  }

  .segment-time {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
    color: var(--primary-on-surface);
    font-family: monospace;
    white-space: nowrap;
    min-width: fit-content;
    /* The seek button of the row, drawn as the plain timestamp it replaces. */
    padding: 0;
    border: none;
    border-radius: var(--radius-sm);
    background: none;
    box-shadow: none;
    text-align: start;
  }

  .segment-time:hover:not(:disabled) {
    background: none;
    box-shadow: none;
  }

  .segment-speaker {
    display: inline-flex;
    min-inline-size: fit-content;
    max-inline-size: 150px;
    border-radius: var(--radius-sm);
  }

  /* A search match on the speaker rings the badge; the global highlight background would
     only tint the gap around it. */
  .segment-speaker.search-match {
    outline: 2px solid var(--highlight-search-ring);
  }

  .segment-speaker.current-match {
    outline: 2px solid var(--highlight-current-ring);
  }

  .segment-text {
    font-size: var(--font-size-md);
    color: var(--text-color);
    line-height: 1.4;
    position: relative;
    padding-inline-start: var(--space-3);
    overflow-wrap: anywhere;
    min-width: 0; /* Allow text to shrink in grid layout */
  }

  /* Issue #755 D15 — a "there is a match here" affordance scannable without scrolling to
     a highlight, ported from the deleted SearchTranscriptModal. Only populated when the
     parent supplies `segmentClassification` (the search-result view). */
  .segment-text.keyword-segment {
    border-inline-start: 3px solid var(--primary-color);
  }
  .segment-text.semantic-segment {
    border-inline-start: 3px solid var(--text-secondary);
  }

  /* Content redaction — "blur" mask style. The backend emits
     <span class="redacted" data-cat="..."> around the original text; we blur it
     and reveal on hover (authorized viewers only see this style at all). */
  .segment-text :global(span.redacted) {
    filter: blur(5px);
    background: var(--surface-hover);
    border-radius: var(--radius-sm);
    cursor: help;
    transition: filter var(--duration-fast) ease;
    user-select: none;
  }
  .segment-text :global(span.redacted:hover) {
    filter: blur(0);
    user-select: text;
  }

  .segment-text::before {
    content: '';
    position: absolute;
    inset-inline-start: 0;
    top: 2px;
    width: 2px;
    height: 20px;
    background: var(--border-hover);
    border-radius: var(--radius-xs);
  }

  .low-confidence-dot {
    display: inline-flex;
    color: var(--warning-text);
    vertical-align: super;
    margin-inline-start: var(--space-0-5);
    cursor: help;
  }

  .edit-button {
    padding: var(--space-2) var(--space-3);
    background: none;
    border: none;
    color: var(--primary-on-surface);
    cursor: pointer;
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-regular);
    transition: all var(--duration-base) ease;
    text-decoration: underline;
    text-decoration-color: transparent;
  }

  .edit-button:hover {
    text-decoration-color: currentcolor;
  }

  .segment-edit-container {
    padding: var(--space-4);
    background: var(--background-secondary);
    border-inline-start: 3px solid var(--primary-color);
  }

  .segment-edit-input {
    margin-top: var(--space-2);
  }

  .segment-textarea {
    width: 100%;
    resize: vertical;
  }

  .segment-edit-actions {
    display: flex;
    justify-content: flex-end;
    gap: var(--space-2);
    margin-top: var(--space-2);
  }

  .segment-edit-actions .btn {
    min-width: 60px;
    justify-content: center;
  }

  :global(.highlight-flash) {
    animation: highlight-flash 2s ease-out;
  }

  @keyframes highlight-flash {
    0% {
      background-color: rgba(var(--accent-rgb), 0.3);
    }
    100% {
      background-color: transparent;
    }
  }

  /* Overlap Group Styles */
  .overlap-group {
    position: relative;
    margin: var(--space-2) 0;
    padding-inline-start: var(--space-3);
    border-inline-start: 3px solid var(--primary-color);
    background: linear-gradient(90deg, rgba(var(--accent-rgb), 0.05) 0%, transparent 100%);
    border-radius: 0 var(--radius-lg) var(--radius-lg) 0;
  }

  .overlap-indicator {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    background: rgba(var(--accent-rgb), 0.1);
    border-radius: 0 var(--radius-md) 0 0;
    font-size: var(--font-size-xs);
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-semibold);
  }

  .overlap-indicator svg {
    color: var(--primary-on-surface);
    opacity: 0.8;
  }

  .overlap-label {
    flex: 1;
  }

  .overlap-time {
    font-family: monospace;
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    font-weight: var(--font-weight-medium);
  }

  .overlap-connector {
    position: absolute;
    inset-inline-start: 6px;
    top: 40px;
    bottom: 8px;
    width: 2px;
    background: var(--primary-color);
    opacity: 0.3;
    border-radius: var(--radius-xs);
  }

  .transcript-segment.in-overlap {
    margin-inline-start: var(--space-1);
    border-inline-start: none;
  }

  .transcript-segment.in-overlap .segment-content {
    background: transparent;
  }

  .transcript-segment.in-overlap:hover .segment-content {
    background: rgba(var(--accent-rgb), 0.1);
  }

  .transcript-segment.first-in-overlap {
    margin-top: var(--space-1);
  }

  .transcript-segment.last-in-overlap {
    margin-bottom: var(--space-1);
  }

  /* Dark mode adjustments for overlap groups */
  :global([data-theme='dark']) .overlap-group {
    background: linear-gradient(90deg, rgba(var(--accent-rgb), 0.08) 0%, transparent 100%);
  }

  :global([data-theme='dark']) .overlap-indicator {
    background: rgba(var(--accent-rgb), 0.15);
  }

  @media (max-width: 768px) {
    /* Stack: [time | speaker] on row 1, [text spanning full width] on row 2 */
    .segment-content {
      grid-template-columns: auto 1fr;
      grid-template-rows: auto auto;
      gap: var(--space-1) var(--space-2);
      padding: var(--space-2);
    }

    .segment-content.monologue {
      grid-template-columns: auto 1fr;
    }

    /* Time stays in column 1 */
    .segment-time {
      font-size: var(--font-size-2xs);
      grid-column: 1;
      grid-row: 1;
    }

    /* Speaker stays in column 2 */
    .segment-speaker-wrapper {
      grid-column: 2;
      grid-row: 1;
    }

    .segment-speaker {
      max-inline-size: none;
    }

    /* Text spans full width on row 2 */
    .segment-text {
      grid-column: 1 / -1;
      grid-row: 2;
      padding-inline-start: 0;
      font-size: var(--font-size-sm);
    }

    .segment-text::before {
      display: none;
    }
  }
</style>
