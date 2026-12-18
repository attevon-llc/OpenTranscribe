<script lang="ts">
  import { SvelteMap } from 'svelte/reactivity';
  import type { Speaker } from '$lib/types/speaker';
  import { createEventDispatcher, onMount, onDestroy } from 'svelte';
  import type { TranscriptSegment } from '$lib/types/media';
  import { type SearchMatch } from '$lib/utils/searchHighlight';
  import { t } from '$stores/app/locale';
  import { translateSpeakerLabel } from '$lib/i18n';
  import axiosInstance from '$lib/axios';
  import { isRequestCancelled } from '$lib/axios';
  import { createDebouncedHandler } from '$lib/utils/debounce';
  import {
    hasExcluded,
    includeRanges,
    includesAny,
    literalView,
    readQueryMatchView,
    type QueryMatchView,
  } from '$lib/transcript/queryMatcher';
  import SearchBar from '$components/ui/SearchBar.svelte';
  import SearchSyntaxHelp from '$components/search/SearchSyntaxHelp.svelte';

  export let transcriptSegments: TranscriptSegment[] = [];
  export let speakerList: Speaker[] = [];
  export let disabled: boolean = false;
  /** File UUID — enables the whole-transcript completeness probe (backend, file-scoped). */
  export let fileUuid: string = '';
  /** Pagination state from the page: are there unloaded segments, and is a load in flight? */
  export let hasMoreSegments: boolean = false;
  export let loadingMoreSegments: boolean = false;
  /** A query handed in by a link ("Show all matches in this file"): opens the bar and runs it once. */
  export let initialQuery: string = '';

  const dispatch = createEventDispatcher();

  let searchQuery = '';
  let currentMatch = 0; // 1-based index into loaded matches
  let totalMatches = 0; // matches within the LOADED window
  let searchMatches: SearchMatch[] = [];
  let searchBar: SearchBar;
  let isVisible = false;

  // What the query looks for, parsed by the server's one parser (phrases, -x, OR, word*) and
  // returned with the count, so this bar finds what the results page found. `queryViewFor` is
  // the query it was parsed from: a view for an older query is never applied to a newer one.
  let queryView: QueryMatchView | null = null;
  let queryViewFor = '';

  // Whole-transcript completeness (backend, file-scoped keyword search). OpenSearch
  // tokenization means this count is approximate, so it is used only as a "there are
  // more matches in unloaded segments" signal — never shown as the authoritative
  // count of loaded matches.
  let backendTotal: number | null = null;
  let backendLoading = false;
  let reqSeq = 0;
  let backendController: AbortController | null = null;

  // Progressive navigation into unloaded segments.
  let pendingAdvance = false;
  let advanceLoads = 0; // bounds how many pages a single "next" will pull in
  const MAX_ADVANCE_LOADS = 8;
  let lastSegmentCount = 0;

  const backendDebounced = createDebouncedHandler(() => probeBackend(searchQuery), 300);

  // ---- Local (in-loaded-window) search --------------------------------------

  function computeMatches(query: string): SearchMatch[] {
    if (!query.trim() || !transcriptSegments?.length) return [];
    // The server's parse when it is for this query; otherwise the query as one literal word
    // (no file to ask, or the request failed).
    const view = queryView && queryViewFor === query ? queryView : literalView(query);

    const speakerMapping = new SvelteMap<string, string>();
    speakerList.forEach((speaker: Speaker) => {
      speakerMapping.set(speaker.name, translateSpeakerLabel(speaker.display_name || speaker.name));
    });

    const matches: SearchMatch[] = [];
    transcriptSegments.forEach((segment, segmentIndex) => {
      if (!segment || typeof segment.text !== 'string') return;

      if (!hasExcluded(segment.text, view)) {
        for (const range of includeRanges(segment.text, view)) {
          matches.push({ segmentIndex, start: range.start, length: range.length, type: 'text' });
        }
      }

      const speakerLabel = segment.speaker_label || segment.speaker?.name || '';
      const displayName =
        speakerMapping.get(speakerLabel) || segment.speaker?.display_name || speakerLabel;
      if (includesAny(speakerLabel, view)) {
        matches.push({ segmentIndex, start: 0, length: speakerLabel.length, type: 'speaker' });
      }
      if (displayName !== speakerLabel && includesAny(displayName, view)) {
        matches.push({ segmentIndex, start: 0, length: displayName.length, type: 'speaker' });
      }
    });
    return matches;
  }

  function emitResults() {
    dispatch('searchResults', {
      matches: searchMatches,
      currentMatch,
      totalMatches,
      query: searchQuery.toLowerCase().trim(),
    });
  }

  function performLocalSearch(query: string) {
    searchMatches = computeMatches(query);
    totalMatches = searchMatches.length;
    lastSegmentCount = transcriptSegments.length;
    currentMatch = totalMatches > 0 ? 1 : 0;
    emitResults();
    if (totalMatches > 0) navigateToMatch(0);
  }

  // Recompute over a grown segment set WITHOUT resetting the user's position.
  function reindexLocal() {
    const prevTotal = totalMatches;
    searchMatches = computeMatches(searchQuery);
    totalMatches = searchMatches.length;
    lastSegmentCount = transcriptSegments.length;
    if (currentMatch > totalMatches) currentMatch = totalMatches;
    emitResults();
    return prevTotal;
  }

  function onSearch(query: string) {
    searchQuery = query;
    if (!query.trim()) {
      clearSearch();
      return;
    }
    performLocalSearch(query); // instant: the query as one literal word until its parse arrives
    backendLoading = true; // show progress until the probe resolves
    backendDebounced.trigger(); // parse + whole-transcript completeness (debounced)
  }

  // The server's parse arrived: re-match the loaded window by it, keeping the user's position.
  function applyParsedView() {
    const hadMatches = totalMatches > 0;
    reindexLocal();
    if (!hadMatches && totalMatches > 0) {
      currentMatch = 1;
      emitResults();
      navigateToMatch(0);
    }
  }

  function clearSearch() {
    backendDebounced.cleanup();
    backendController?.abort();
    reqSeq++;
    queryView = null;
    queryViewFor = '';
    searchMatches = [];
    totalMatches = 0;
    currentMatch = 0;
    backendTotal = null;
    backendLoading = false;
    pendingAdvance = false;
    advanceLoads = 0;
    emitResults();
  }

  // ---- Whole-transcript completeness probe (backend) ------------------------

  async function probeBackend(query: string) {
    if (!query.trim() || !fileUuid) {
      backendTotal = null;
      backendLoading = false;
      return;
    }
    backendController?.abort();
    const controller = new AbortController();
    backendController = controller;
    const seq = ++reqSeq;
    backendLoading = true;
    try {
      // Lightweight count endpoint (size=0, no snippets/embeddings) — fast + concurrent.
      const resp = await axiosInstance.get('/search/count', {
        params: { q: query, file_uuid: fileUuid },
        signal: controller.signal,
      });
      if (seq !== reqSeq) return; // stale — a newer query superseded this one
      backendTotal = typeof resp.data?.total === 'number' ? resp.data.total : 0;
      queryView = readQueryMatchView(resp.data?.query);
      queryViewFor = query;
      if (queryView) applyParsedView();
    } catch (err) {
      if (isRequestCancelled(err)) return;
      // Degrade gracefully to loaded-window-only search of the query as one literal word.
      if (seq === reqSeq) backendTotal = null;
    } finally {
      if (seq === reqSeq) backendLoading = false;
    }
  }

  // ---- Navigation (with progressive load-more into unloaded segments) --------

  function moreMatchesMayExist(): boolean {
    // The count endpoint returns matching *chunks* across the whole file; when the
    // term is present anywhere and unloaded segments remain, more matches may lie
    // beyond the loaded window. Progressive loading stops once a page yields no new
    // matches (see the reactive block) or the transcript is fully loaded.
    return hasMoreSegments && (backendTotal ?? 0) > 0;
  }

  function requestMoreSegments() {
    if (!loadingMoreSegments && hasMoreSegments) dispatch('loadMore');
  }

  function navigateToNext() {
    if (totalMatches > 0 && currentMatch < totalMatches) {
      currentMatch += 1;
      navigateToMatch(currentMatch - 1);
      emitResults();
      return;
    }
    // At/after the last loaded match: pull in more of the transcript if matches remain.
    if (moreMatchesMayExist() && advanceLoads < MAX_ADVANCE_LOADS) {
      pendingAdvance = true;
      advanceLoads += 1;
      requestMoreSegments();
      return;
    }
    if (totalMatches > 0) {
      currentMatch = 1; // wrap
      navigateToMatch(0);
      emitResults();
    }
  }

  function navigateToPrevious() {
    if (totalMatches === 0) return;
    currentMatch = currentMatch > 1 ? currentMatch - 1 : totalMatches;
    navigateToMatch(currentMatch - 1);
    emitResults();
  }

  function navigateToMatch(matchIndex: number, autoSeek: boolean = false) {
    if (matchIndex < 0 || matchIndex >= searchMatches.length) return;
    const match = searchMatches[matchIndex];
    if (!match || match.segmentIndex < 0 || match.segmentIndex >= transcriptSegments.length) return;
    const segment = transcriptSegments[match.segmentIndex];
    if (!segment) return;

    dispatch('navigateToMatch', { match, segment, segmentIndex: match.segmentIndex, autoSeek });

    // Scroll to the segment (defer a frame so freshly loaded rows are in the DOM).
    requestAnimationFrame(() => {
      const el = document.querySelector(`[data-segment-id="${segment.uuid}"]`);
      if (!el) return;
      el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'nearest' });
      el.classList.add('search-current-match');
      // Matches the `search-pulse 1s` animation on `.search-current-match`
      // (src/styles/search.css) — was 2000ms, double the actual animation length.
      setTimeout(() => el.classList.remove('search-current-match'), 1000);
    });
  }

  function seekToCurrentMatch() {
    if (totalMatches === 0 || currentMatch < 1) return;
    const match = searchMatches[currentMatch - 1];
    if (!match) return;
    const segment = transcriptSegments[match.segmentIndex];
    if (!segment) return;
    dispatch('navigateToMatch', {
      match,
      segment,
      segmentIndex: match.segmentIndex,
      autoSeek: true,
    });
  }

  // Renaming a speaker changes what `computeMatches` produces without changing the
  // segment count, so a count-only trigger left `type: 'speaker'` matches pointing at the
  // old name — searching the name the user had just typed found nothing. Fold the current
  // display names into the trigger.
  $: speakerNameSignature = speakerList
    .map((speaker: Speaker) => `${speaker.name}=${speaker.display_name || ''}`)
    .join('|');
  let lastSpeakerNameSignature = '';

  // When the page appends newly loaded segments or a speaker is renamed, re-index and (if
  // the user pressed "next" past the loaded window) advance to the first newly revealed
  // match.
  function syncAfterSegmentsChange(
    visible: boolean,
    query: string,
    segmentCount: number,
    signature: string
  ) {
    if (!visible || !query.trim()) return;
    if (segmentCount === lastSegmentCount && signature === lastSpeakerNameSignature) return;
    lastSpeakerNameSignature = signature;
    const prevTotal = reindexLocal();
    if (!pendingAdvance) return;
    if (totalMatches > prevTotal) {
      pendingAdvance = false;
      advanceLoads = 0;
      currentMatch = prevTotal + 1;
      navigateToMatch(currentMatch - 1);
      emitResults();
    } else if (moreMatchesMayExist() && advanceLoads < MAX_ADVANCE_LOADS) {
      advanceLoads += 1;
      requestMoreSegments(); // keep pulling pages until a new match appears
    } else {
      pendingAdvance = false;
      advanceLoads = 0;
    }
  }

  $: syncAfterSegmentsChange(
    isVisible,
    searchQuery,
    transcriptSegments.length,
    speakerNameSignature
  );

  // ---- Counter / status presentation ----------------------------------------

  $: moreAvailable = hasMoreSegments && (backendTotal ?? 0) > 0;
  $: counterText = (() => {
    if (totalMatches > 0) {
      const base = $t('transcriptSearch.matchCounter', {
        current: currentMatch,
        total: totalMatches,
      });
      return moreAvailable ? `${base}+` : base;
    }
    if (searchQuery.trim() && !backendLoading) {
      // Nothing in the loaded window; matches may still live in unloaded segments.
      if (moreAvailable) return $t('transcriptSearch.moreInTranscript');
      return '';
    }
    return '';
  })();
  $: noResults =
    !!searchQuery.trim() &&
    totalMatches === 0 &&
    !backendLoading &&
    !(backendTotal && backendTotal > 0);
  $: statusText = backendLoading ? $t('transcriptSearch.searchingAll') : '';

  // ---- Ctrl+F open / Escape close -------------------------------------------

  function handleGlobalKeydown(event: KeyboardEvent) {
    if ((event.ctrlKey || event.metaKey) && event.key === 'f') {
      event.preventDefault();
      openSearch();
    } else if (event.key === 'Escape' && isVisible) {
      // Close from anywhere while the find bar is open (focus may be on a nav button).
      closeSearch();
    }
  }

  function openSearch() {
    isVisible = true;
    setTimeout(() => searchBar?.focus(), 50);
  }

  // Once the file is known, so the count probe (which carries the parse) has a file to ask about.
  let initialQueryApplied = false;
  function applyInitialQuery(query: string, uuid: string) {
    if (initialQueryApplied || !query.trim() || !uuid) return;
    initialQueryApplied = true;
    isVisible = true;
    searchQuery = query.trim();
    onSearch(searchQuery);
  }
  $: applyInitialQuery(initialQuery, fileUuid);

  function closeSearch() {
    isVisible = false;
    searchQuery = '';
    clearSearch();
  }

  function handleBarKeydown(event: CustomEvent<KeyboardEvent>) {
    if (event.detail.key === 'Escape' && isVisible) closeSearch();
  }

  onMount(() => {
    if (typeof window !== 'undefined') window.addEventListener('keydown', handleGlobalKeydown);
  });

  onDestroy(() => {
    if (typeof window !== 'undefined') window.removeEventListener('keydown', handleGlobalKeydown);
    backendDebounced.cleanup();
    backendController?.abort();
  });
</script>

{#if isVisible}
  <div class="transcript-search" class:disabled>
    <SearchBar
      bind:this={searchBar}
      bind:value={searchQuery}
      {disabled}
      size="sm"
      debounceMs={0}
      showNav
      navDisabled={totalMatches === 0}
      loading={backendLoading}
      {counterText}
      {statusText}
      {noResults}
      placeholder={$t('transcriptSearch.placeholder')}
      ariaLabel={$t('transcriptSearch.ariaLabel')}
      clearLabel={$t('transcriptSearch.closeSearchTitle')}
      nextLabel={$t('transcriptSearch.nextMatchTitle')}
      previousLabel={$t('transcriptSearch.previousMatchTitle')}
      on:search={({ detail }) => onSearch(detail.value)}
      on:clear={closeSearch}
      on:next={navigateToNext}
      on:previous={navigateToPrevious}
      on:keydown={handleBarKeydown}
    />
    <SearchSyntaxHelp />
    <button
      class="jump-button"
      on:click={seekToCurrentMatch}
      disabled={totalMatches === 0}
      title={$t('transcriptSearch.jumpToMatchTitle')}
      aria-label={$t('transcriptSearch.jumpToMatchAriaLabel')}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        width="12"
        height="12"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <polygon points="5 3 19 12 5 21 5 3"></polygon>
      </svg>
    </button>
    <button
      class="close-button"
      on:click={closeSearch}
      title={$t('transcriptSearch.closeSearchTitle')}
      aria-label={$t('transcriptSearch.closeSearchTitle')}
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
      >
        <path d="M18 6L6 18M6 6l12 12" />
      </svg>
    </button>
  </div>
{:else}
  <div class="search-trigger">
    <button
      class="search-trigger-button"
      on:click={openSearch}
      title={$t('transcriptSearch.searchButtonTitle')}
      {disabled}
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
      >
        <circle cx="11" cy="11" r="8"></circle>
        <path d="M21 21l-4.35-4.35"></path>
      </svg>
      {$t('transcriptSearch.searchButtonLabel')}
    </button>
  </div>
{/if}

<style>
  .transcript-search {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    width: 100%;
    margin: 0 0 var(--space-1-5) 0;
  }

  .transcript-search.disabled {
    opacity: 0.6;
    pointer-events: none;
  }

  .jump-button {
    display: flex;
    align-items: center;
    justify-content: center;
    height: 32px;
    padding: 0 var(--space-2);
    background: var(--primary-color);
    border: 1px solid var(--primary-color);
    border-radius: var(--radius-sm);
    color: var(--text-on-solid);
    cursor: pointer;
    transition:
      background var(--duration-fast) ease,
      opacity var(--duration-fast) ease;
    flex-shrink: 0;
  }

  .jump-button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .jump-button:hover:not(:disabled) {
    background: var(--primary-hover);
  }

  .close-button {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    /* MUST reset the global button padding (#746). `form-elements.css` sets
       `button { padding: 0.6rem 1.2rem }` = 38.4px horizontal, which is wider
       than this 32px box; with `box-sizing: border-box` the content box clamps
       to ZERO and the 16px icon inside is squashed to `width: 0` — a button
       that renders as an empty outline in BOTH themes. That "both themes" part
       is the tell that it is a sizing bug, not a contrast one. */
    padding: 0;
    background: none;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    cursor: pointer;
    transition:
      background var(--duration-fast) ease,
      color var(--duration-fast) ease;
    flex-shrink: 0;
  }

  .close-button:hover {
    background: var(--button-hover);
    color: var(--text-color);
  }

  .search-trigger {
    margin: 0 0 var(--space-1-5) 0;
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    display: flex;
    align-items: center;
    height: 40px;
    width: fit-content;
    min-width: 120px;
  }

  .search-trigger-button {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    padding: var(--space-2-5) var(--space-4);
    background: transparent;
    border: none;
    color: var(--text-secondary);
    cursor: pointer;
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-medium);
    transition:
      background var(--duration-fast) ease,
      color var(--duration-fast) ease;
    border-radius: var(--radius-md);
    width: 100%;
    height: 100%;
  }

  .search-trigger-button:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .search-trigger-button:hover:not(:disabled) {
    background: var(--hover-color);
    color: var(--text-color);
  }
</style>
