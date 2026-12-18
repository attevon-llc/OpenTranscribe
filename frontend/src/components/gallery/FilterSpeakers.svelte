<script lang="ts">
  /**
   * The Speakers facet of the filter sidebar: the named people (quick chips plus a searchable
   * dropdown), and ONE "files with unlabeled speakers" chip for diarization placeholders (#743).
   * Owns its own load, server-side search and push-invalidation refresh.
   */
  import { createEventDispatcher, onMount, onDestroy } from 'svelte';
  import FilterChipButton from '$components/ui/FilterChipButton.svelte';
  import SearchableMultiSelect from '$components/ui/SearchableMultiSelect.svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import {
    loadSpeakers,
    speakerLabel,
    SPEAKER_FILTER_PAGE_SIZE,
    type FilterSpeaker,
  } from '$lib/gallery/filterData';
  import { toggleItem } from '$lib/gallery/filterChips';
  import { latestOnly } from '$lib/utils/latestOnly';
  import { createDebouncedHandler } from '$lib/utils/debounce';
  import { translateSpeakerLabel } from '$lib/i18n';
  import { t } from '$stores/locale';

  /** Speaker labels the filter currently holds. */
  export let selectedSpeakers: string[] = [];

  const dispatch = createEventDispatcher<{ change: string[] }>();

  /** The option shape SearchableMultiSelect expects (its own `Option` type is component-local). */
  type MultiSelectOption = { id: string; name: string; count: number };

  let allSpeakers: FilterSpeaker[] = [];
  let loadingSpeakers = false;
  let errorSpeakers: string | null = null;
  let speakersTruncated = false;

  // Named people vs. unlabeled diarization placeholders (#743).
  //
  // The API flags any entry no human has named with `is_unnamed`. A placeholder
  // is scoped to ONE FILE — `SPEAKER_00` in two recordings is two different
  // people — so these must NEVER be rendered as people. They are collapsed into
  // a single "files with unlabeled speakers" facet below, which is a true
  // statement about a file instead of a false one about a person.
  $: namedSpeakers = allSpeakers.filter((speaker) => !speaker.is_unnamed);
  $: unlabeledSpeakers = allSpeakers.filter((speaker) => speaker.is_unnamed);
  $: unlabeledLabels = unlabeledSpeakers.map(speakerLabel);
  $: unlabeledSelected =
    unlabeledLabels.length > 0 &&
    unlabeledLabels.every((label) => selectedSpeakers.includes(label));

  $: dropdownSpeakers = namedSpeakers.map(
    (speaker): MultiSelectOption => ({
      id: speaker.uuid,
      name: translateSpeakerLabel(speakerLabel(speaker)),
      count: speaker.media_count || 0,
    })
  );

  $: selectedSpeakerIds = namedSpeakers
    .filter((speaker) => selectedSpeakers.includes(speakerLabel(speaker)))
    .map((speaker) => speaker.uuid);

  // Only the newest load's outcome lands (`latestOnly`): a superseded load leaves the section to
  // the newer one, and a cancelled one is not an error.
  const speakersLoad = latestOnly(loadSpeakers);

  async function fetchSpeakers(q = '') {
    loadingSpeakers = true;
    errorSpeakers = null;
    const outcome = await speakersLoad(q);
    if (outcome.kind === 'superseded') return;
    loadingSpeakers = false;
    if (outcome.kind === 'ok') {
      speakersTruncated = outcome.value.truncated;
      allSpeakers = outcome.value.speakers;
    } else if (outcome.kind === 'error') {
      console.error('Error fetching speakers:', outcome.cause);
      allSpeakers = [];
      speakersTruncated = false;
      errorSpeakers = outcome.message;
    }
  }

  /** Debounced so typing a speaker name doesn't fire one request per keystroke. */
  const SPEAKER_SEARCH_DEBOUNCE_MS = 300;
  let speakerSearchQuery = '';
  let searchingSpeakers = false;
  const debouncedSpeakerSearch = createDebouncedHandler(async () => {
    await fetchSpeakers(speakerSearchQuery);
    searchingSpeakers = false;
  }, SPEAKER_SEARCH_DEBOUNCE_MS);

  function scheduleSpeakerSearch() {
    searchingSpeakers = true;
    debouncedSpeakerSearch.trigger();
  }

  function change(next: string[]) {
    dispatch('change', next);
  }

  function toggleSpeaker(speaker: string) {
    change(toggleItem(selectedSpeakers, speaker));
  }

  /**
   * Toggle the "files with unlabeled speakers" facet (#743).
   *
   * Selects (or clears) EVERY unlabeled diarization label at once. The server
   * ORs the `speaker` params, so this resolves to "files that still contain a
   * speaker nobody has named" — the review question a user actually has —
   * without ever claiming that `SPEAKER_00` is one person across files.
   */
  function toggleUnlabeledSpeakers() {
    if (unlabeledSelected) {
      change(selectedSpeakers.filter((s) => !unlabeledLabels.includes(s)));
    } else {
      change([
        ...selectedSpeakers,
        ...unlabeledLabels.filter((label) => !selectedSpeakers.includes(label)),
      ]);
    }
  }

  function handleSpeakerSelect(event: CustomEvent) {
    const speaker = allSpeakers.find((s) => s.uuid === event.detail.id);
    if (speaker) {
      const speakerName = speaker.display_name || speaker.name;
      if (!selectedSpeakers.includes(speakerName)) change([...selectedSpeakers, speakerName]);
    }
  }

  function handleSpeakerDeselect(event: CustomEvent) {
    const speaker = allSpeakers.find((s) => s.uuid === event.detail.id);
    if (speaker) {
      const speakerName = speaker.display_name || speaker.name;
      change(selectedSpeakers.filter((s) => s !== speakerName));
    }
  }

  // Push-based cache invalidation from the WebSocket.
  function handleCacheInvalidation(event: Event) {
    const scope = (event as CustomEvent).detail?.scope;
    // Re-fetch under whatever the user is currently typing, not the unfiltered
    // default — otherwise a push-invalidation while searching would silently
    // discard the in-progress search and repopulate the full list underneath it.
    if (scope === 'speakers' || scope === 'all') void fetchSpeakers(speakerSearchQuery);
  }

  onMount(() => {
    void fetchSpeakers();
    window.addEventListener('cache-invalidated', handleCacheInvalidation);
    return () => window.removeEventListener('cache-invalidated', handleCacheInvalidation);
  });

  onDestroy(() => debouncedSpeakerSearch.cleanup());
</script>

<div class="filter-section">
  <h3>{$t('common.speakers')}</h3>
  <!-- No standalone search input here. The dropdown below already owns a
       search box, and its `on:search` drives the same server-side fetch, so a
       second input beside it was pure redundancy: two search fields plus the
       quick chips, all filtering one list. -->
  {#if loadingSpeakers && !searchingSpeakers}
    <p class="loading-text">{$t('filter.loadingSpeakers')}</p>
  {:else if errorSpeakers}
    <EmptyState
      icon="warning"
      title={$t('filter.speakersLoadFailed')}
      description={$t('filter.facetLoadFailedHelp')}
      padding="12px 0"
    >
      <button
        class="retry-button"
        data-testid="speakers-retry"
        on:click={() => fetchSpeakers(speakerSearchQuery)}
      >
        {$t('filter.retry')}
      </button>
    </EmptyState>
  {:else}
    {#if namedSpeakers.length === 0}
      <p class="empty-text">
        {#if speakerSearchQuery.trim()}
          {$t('filter.noSpeakersMatchSearch')}
        {:else if unlabeledSpeakers.length > 0}
          {$t('filter.noNamedSpeakers')}
        {:else}
          {$t('filter.noSpeakersDetected')}
        {/if}
      </p>
    {:else}
      <div class="speakers-list">
        {#each namedSpeakers.slice(0, 4) as speaker, i (i)}
          <FilterChipButton
            class="speaker-button"
            selected={selectedSpeakers.includes(speakerLabel(speaker))}
            count={speaker.media_count || null}
            on:click={() => toggleSpeaker(speakerLabel(speaker))}
            title={$t('filter.speakerTooltip', {
              speaker: translateSpeakerLabel(speakerLabel(speaker)),
              count: speaker.media_count
                ? $t('filter.speakerAppearsInFiles', { count: speaker.media_count })
                : '',
            })}
          >
            {translateSpeakerLabel(speakerLabel(speaker))}
          </FilterChipButton>
        {/each}
      </div>
      <div class="dropdown-section">
        <SearchableMultiSelect
          options={dropdownSpeakers}
          selectedIds={selectedSpeakerIds}
          placeholder={$t('filter.selectSpeakersPlaceholder')}
          maxHeight="300px"
          showCounts={true}
          on:select={handleSpeakerSelect}
          on:deselect={handleSpeakerDeselect}
          on:search={(e) => {
            speakerSearchQuery = e.detail.term;
            scheduleSpeakerSearch();
          }}
        />
        {#if searchingSpeakers}
          <div class="speaker-search-status">
            <Spinner label={$t('common.loading')} size="small" />
          </div>
        {/if}
      </div>
    {/if}
    <!-- Unlabeled speakers: ONE facet, never a list of pseudo-people (#743). -->
    {#if unlabeledSpeakers.length > 0}
      <div class="speakers-list">
        <FilterChipButton
          class="speaker-button"
          selected={unlabeledSelected}
          data-testid="unlabeled-speakers-facet"
          on:click={toggleUnlabeledSpeakers}
          title={$t('filter.unlabeledSpeakersTooltip')}
        >
          {$t('filter.unlabeledSpeakers')}
        </FilterChipButton>
      </div>
      <small class="input-help">{$t('filter.unlabeledSpeakersHelp')}</small>
    {/if}
    {#if speakersTruncated}
      <small class="input-help" data-testid="speakers-truncated">
        {$t('filter.speakersTruncated', { count: SPEAKER_FILTER_PAGE_SIZE })}
      </small>
    {/if}
  {/if}
</div>

<style>
  /* Status row for the dropdown's server-side speaker search. */
  .speaker-search-status {
    display: flex;
    align-items: center;
    justify-content: center;
    padding: var(--space-1-5) 0;
  }
</style>
