<script lang="ts">
  import SanitizedHtml from '$components/ui/SanitizedHtml.svelte';
  import { resolve } from '$app/paths';
  /**
   * One transcript hit as a compact search-engine result: title, one muted meta line,
   * 1-2 snippets. Everything else is progressive disclosure: the caret at the top
   * inline-end corner collapses the whole match list (`matchesOpen`, owned by the page so
   * it survives navigation), "Show N more matches", and the details control, which pins
   * this hit in the page's info panel (wide layout, "Pin details", `aria-pressed`) or
   * expands the same info card inline (narrow layout, "Details", `aria-expanded`). See
   * docs/design/search_results_ux_audit.md and search_polish_round2_plan.md.
   */
  import { createEventDispatcher } from 'svelte';
  import type { SearchHit, SearchOccurrence as SearchOccurrenceType } from '$stores/search/search';
  import { t, locale } from '$stores/locale';
  import { prefetchFileDetails, cancelPrefetch } from '$lib/gallery/prefetch';
  import { formatClock, formatDate } from '$lib/utils/formatting';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import SearchOccurrence from './SearchOccurrence.svelte';
  import SearchPreviewButton, { type PreviewPlaybackState } from './SearchPreviewButton.svelte';
  import SearchResultInfoCard from './SearchResultInfoCard.svelte';

  export let hit: SearchHit;
  export let activePreview: { fileUuid: string; startTime: number; playing: boolean } | null = null;
  /** Wide layout: the details control pins the page's info panel instead of expanding inline. */
  export let panelMode = false;
  /** This hit is pinned in the info panel. */
  export let selected = false;
  /** id of the page's info panel, for `aria-controls` in panel mode. */
  export let panelId: string | undefined = undefined;
  /** The match list is shown; the caret toggles it via `toggleMatches`. */
  export let matchesOpen = true;
  /** The current query, for the inline info card's filtered-search chip links. */
  export let query = '';

  const dispatch = createEventDispatcher();

  let expanded = false;
  let detailsOpen = false;

  $: maxVisible = hit.has_both_match_types ? 2 : 1;
  $: visibleOccurrences = expanded ? hit.occurrences : hit.occurrences.slice(0, maxVisible);
  $: hiddenCount = hit.occurrences.length - maxVisible;
  // The card carries at most SEARCH_MAX_SNIPPETS_PER_FILE occurrences; the file's own find bar
  // pages through every one of the `total_occurrences`.
  $: showAllParams =
    hit.total_occurrences > hit.occurrences.length && query.trim()
      ? new URLSearchParams({
          q: query,
          ...(hit.occurrences[0] ? { t: String(hit.occurrences[0].start_time) } : {}),
        }).toString()
      : null;
  $: hasMatches = hit.occurrences.length > 0;
  $: occurrencesId = `search-result-occurrences-${hit.file_uuid}`;
  $: inlineDetailsId = `search-result-details-${hit.file_uuid}`;

  // `preview` is passed in rather than read from the prop so the template call below
  // lists it as a dependency: a legacy-mode `{#each}` re-evaluates a call only when one
  // of its arguments changes, and the page swaps `activePreview` with `hit` unchanged.
  function playbackState(
    occurrence: SearchOccurrenceType,
    preview: typeof activePreview
  ): PreviewPlaybackState {
    if (
      !preview ||
      preview.fileUuid !== hit.file_uuid ||
      preview.startTime !== occurrence.start_time
    ) {
      return 'idle';
    }
    return preview.playing ? 'playing' : 'paused';
  }

  function handlePreviewClick(occurrence: SearchOccurrenceType) {
    if (playbackState(occurrence, activePreview) !== 'idle') {
      dispatch('togglePlayback');
      return;
    }
    dispatch('preview', {
      fileUuid: hit.file_uuid,
      title: hit.title,
      startTime: occurrence.start_time,
      speaker: occurrence.speaker,
      contentType: hit.content_type || '',
    });
  }

  function handleDetailsClick() {
    if (panelMode) {
      dispatch('toggleDetails', hit.file_uuid);
    } else {
      detailsOpen = !detailsOpen;
    }
  }
</script>

<!-- Hover and keyboard focus both drive the info panel; neither clears it on leave, so
     moving the pointer across to the panel never makes it vanish. -->
<article
  class="result-card"
  class:selected={panelMode && selected}
  on:mouseenter={() => dispatch('inspect', hit.file_uuid)}
  on:focusin={() => dispatch('inspect', hit.file_uuid)}
>
  <div class="result-header">
    <a
      href={resolve('/files/[id]', { id: hit.file_uuid })}
      class="result-title"
      on:mouseenter={() => prefetchFileDetails(hit.file_uuid)}
      on:mouseleave={cancelPrefetch}
    >
      {#if hit.content_type?.startsWith('video/')}
        <svg
          class="media-type-icon"
          aria-hidden="true"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <polygon points="23 7 16 12 23 17 23 7"></polygon>
          <rect x="1" y="5" width="15" height="14" rx="2" ry="2"></rect>
        </svg>
      {:else}
        <svg
          class="media-type-icon"
          aria-hidden="true"
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"></path>
          <path d="M19 10v2a7 7 0 0 1-14 0v-2"></path>
        </svg>
      {/if}
      <span dir="auto">
        {#if hit.title_highlighted}<SanitizedHtml
            html={hit.title_highlighted}
          />{:else}{hit.title}{/if}
      </span>
    </a>
    <p class="result-meta">
      {#if hit.upload_time}<span>{formatDate(hit.upload_time, $locale)}</span>{/if}
      {#if hit.duration > 0}<span>{formatClock(hit.duration)}</span>{/if}
      {#if hit.relevance_percent > 0}
        <span
          class="relevance"
          class:dual={hit.has_both_match_types}
          title={hit.has_both_match_types ? $t('search.dualMatchTooltip') : undefined}
        >
          {$t('search.relevanceShort', { percent: hit.relevance_percent })}
        </span>
      {/if}
    </p>
    {#if hasMatches}
      <button
        type="button"
        class="matches-toggle"
        aria-expanded={matchesOpen}
        aria-controls={occurrencesId}
        aria-label={$t('search.matchesToggle')}
        title={$t('search.matchesToggle')}
        on:click={() => dispatch('toggleMatches', hit.file_uuid)}
      >
        <MenuIcon name="chevron-down" size={18} />
      </button>
    {/if}
  </div>

  <ul class="occurrence-list" id={occurrencesId} hidden={!matchesOpen}>
    {#each matchesOpen ? visibleOccurrences : [] as occurrence (occurrence.chunk_index)}
      <li class="occurrence-row">
        <SearchPreviewButton
          state={playbackState(occurrence, activePreview)}
          on:click={() => handlePreviewClick(occurrence)}
        />
        <div class="occurrence-body">
          {#if hit.has_both_match_types}
            <span class="occurrence-type-label" class:exact={occurrence.has_keyword_match}>
              {occurrence.has_keyword_match ? $t('search.exactLabel') : $t('search.relatedLabel')}
            </span>
          {/if}
          <SearchOccurrence {occurrence} fileUuid={hit.file_uuid} />
        </div>
      </li>
    {/each}
  </ul>

  <div class="result-actions">
    {#if matchesOpen && hiddenCount > 0}
      <button
        type="button"
        class="text-btn show-more"
        aria-expanded={expanded}
        aria-controls={occurrencesId}
        on:click={() => (expanded = !expanded)}
      >
        {expanded ? $t('search.showLess') : $t('search.showMore', { count: hiddenCount })}
      </button>
    {/if}
    {#if showAllParams}
      <a
        class="text-btn show-all-in-file"
        href={resolve(`/files/[id]?${showAllParams}`, { id: hit.file_uuid })}
      >
        {$t('search.showAllInFile', { count: hit.total_occurrences })}
      </a>
    {/if}
    {#if panelMode}
      <button
        type="button"
        class="text-btn details-btn pin"
        aria-pressed={selected}
        aria-controls={panelId}
        on:click={handleDetailsClick}
      >
        <MenuIcon name="pin" size={14} />{$t('search.pinDetails')}
      </button>
    {:else}
      <button
        type="button"
        class="text-btn details-btn disclosure"
        aria-expanded={detailsOpen}
        aria-controls={inlineDetailsId}
        on:click={handleDetailsClick}
      >
        {$t('search.showDetails')}<MenuIcon name="chevron-down" size={14} />
      </button>
    {/if}
    <button
      type="button"
      class="text-btn view-transcript-btn"
      title={$t('search.viewFullTranscript')}
      on:click={() =>
        dispatch('viewTranscript', {
          fileUuid: hit.file_uuid,
          title: hit.title,
          occurrences: hit.occurrences,
        })}
    >
      {$t('search.viewTranscript')}
    </button>
  </div>

  {#if !panelMode && detailsOpen}
    <SearchResultInfoCard
      {hit}
      {query}
      variant="inline"
      id={inlineDetailsId}
      on:filterTag
      on:filterCollection
    />
  {/if}
</article>

<style>
  .result-card {
    padding: var(--space-3-5) var(--space-4);
    margin-bottom: var(--space-2);
    border: 1px solid transparent;
    border-radius: var(--radius-xl);
    transition:
      border-color var(--duration-fast),
      background-color var(--duration-fast);
  }

  .result-card:hover,
  .result-card:focus-within {
    background: var(--hover-color);
  }

  .result-card.selected {
    border-color: var(--primary-color);
    background: rgba(var(--primary-color-rgb), 0.06);
  }

  :global([data-theme='dark']) .result-card.selected {
    background: rgba(var(--primary-color-rgb), 0.1);
  }

  /* Title and meta on the start side; the match-list caret pinned to the top inline-end
     corner (top-left in RTL), whatever the title's length. */
  .result-header {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    column-gap: var(--space-2);
  }

  .result-header > :not(.matches-toggle) {
    grid-column: 1;
  }

  .matches-toggle {
    grid-column: 2;
    grid-row: 1 / span 2;
    align-self: start;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    margin-block-start: calc(-1 * var(--space-1));
    margin-inline-end: calc(-1 * var(--space-1-5));
    padding: 0;
    border: none;
    border-radius: var(--radius-md);
    background: transparent;
    /* form-elements.css gives a bare <button> a shadow and a hover scale + fill. */
    box-shadow: none;
    color: var(--text-secondary);
    cursor: pointer;
  }

  .matches-toggle:hover {
    background: var(--surface-color);
    color: var(--text-color);
    box-shadow: none;
    transform: none;
  }

  .matches-toggle:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 1px;
  }

  /* Collapsed: chevron points down ("open me"); open: it turns to point up. */
  .matches-toggle :global(.menu-icon),
  .details-btn.disclosure :global(.menu-icon) {
    transition: transform var(--duration-base) ease;
  }

  .matches-toggle[aria-expanded='true'] :global(.menu-icon),
  .details-btn.disclosure[aria-expanded='true'] :global(.menu-icon) {
    transform: rotate(180deg);
  }

  @media (prefers-reduced-motion: reduce) {
    .matches-toggle :global(.menu-icon),
    .details-btn.disclosure :global(.menu-icon) {
      transition: none;
    }
  }

  /* Search-engine convention: one run of link-coloured text, not a flex row — as
     inline-flex each highlighted <mark> became a flex item and split words. */
  .result-title {
    display: block;
    min-width: 0;
    font-size: var(--font-size-lg);
    font-weight: var(--font-weight-medium);
    color: var(--primary-on-surface);
    text-decoration: none;
    line-height: var(--line-height-tight);
    overflow-wrap: break-word;
  }

  .result-title:hover {
    text-decoration: underline;
  }

  .media-type-icon {
    vertical-align: -2px;
    margin-inline-end: var(--space-1-5);
    opacity: 0.7;
  }

  .result-meta {
    display: flex;
    flex-wrap: wrap;
    margin: var(--space-1) 0 var(--space-2);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .result-meta > span + span::before {
    content: '·';
    padding-inline: var(--space-1-5);
  }

  .relevance.dual {
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-medium);
  }

  .occurrence-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  /* `display: flex` above would otherwise override the `hidden` attribute. */
  .occurrence-list[hidden] {
    display: none;
  }

  .occurrence-row {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2-5);
  }

  .occurrence-body {
    flex: 1;
    min-width: 0;
  }

  .occurrence-type-label {
    display: inline-block;
    margin-bottom: var(--space-0-5);
    padding: 0 var(--space-1-5);
    border-radius: var(--radius-sm);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-medium);
    text-transform: uppercase;
    letter-spacing: 0.03em;
    background: rgba(var(--warning-color-rgb), 0.1);
    color: var(--warning-text);
  }

  .occurrence-type-label.exact {
    background: color-mix(in srgb, var(--highlight-search) 18%, transparent);
  }

  .result-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1) var(--space-4);
    margin-top: var(--space-2);
    padding-inline-start: calc(var(--space-icon-column) + var(--space-2-5));
  }

  .details-btn {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  /* Pinned is a real pressed state: a tinted pill with a filled pin, not just a weight
     change, so the click always shows. */
  .details-btn.pin {
    padding: var(--space-0-5) var(--space-2);
    margin-inline: calc(-1 * var(--space-2));
    border-radius: var(--radius-pill);
  }

  .details-btn.pin[aria-pressed='true'] {
    background: rgba(var(--primary-color-rgb), 0.12);
    font-weight: var(--font-weight-medium);
  }

  .details-btn.pin[aria-pressed='true']:hover {
    background: rgba(var(--primary-color-rgb), 0.18);
  }

  .details-btn.pin[aria-pressed='true'] :global(.menu-icon) {
    fill: currentcolor;
  }

  :global([data-theme='dark']) .details-btn.pin[aria-pressed='true'] {
    background: rgba(var(--primary-color-rgb), 0.22);
  }

  .details-btn.disclosure[aria-expanded='true'] {
    font-weight: var(--font-weight-medium);
  }

  @media (max-width: 768px) {
    .result-card {
      padding: var(--space-3) var(--space-2);
    }

    .result-title {
      font-size: var(--font-size-body);
    }

    .result-actions {
      padding-inline-start: 0;
    }
  }
</style>
