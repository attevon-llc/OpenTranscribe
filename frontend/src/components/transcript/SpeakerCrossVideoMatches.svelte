<script lang="ts">
  import { slide } from 'svelte/transition';
  import InfoIcon from '$components/ui/InfoIcon.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import type { CrossVideoMatch, SpeakerEditorEntry } from '$lib/types/speaker';
  import { isPlaceholderSpeakerName } from '$lib/utils/speakerNames';
  import { t } from '$stores/locale';

  export let speaker: SpeakerEditorEntry;

  // Helper function to check if speaker has cross-video matches to display
  function hasCrossVideoMatches(
    speaker: SpeakerEditorEntry
  ): speaker is SpeakerEditorEntry & { cross_video_matches: CrossVideoMatch[] } {
    if (!speaker.cross_video_matches || speaker.cross_video_matches.length === 0) {
      return false;
    }
    // Only labeled speakers have cross-video matches (appears in X videos).
    // Uses the shared placeholder contract rather than a local
    // `.startsWith('SPEAKER_')`, which also swallowed a genuinely named speaker
    // such as "SPEAKER_OF_THE_HOUSE" — see `$lib/utils/speakerNames`.
    return !isPlaceholderSpeakerName(speaker.display_name);
  }
</script>

<!-- Cross-video speaker detection - Below text input -->
{#if hasCrossVideoMatches(speaker)}
  <div class="cross-video-compact">
    <div
      class="compact-header"
      role="presentation"
      on:click={() => (speaker.showMatches = !speaker.showMatches)}
    >
      <span class="compact-text">
        {speaker.cross_video_matches.length !== 1
          ? $t('transcript.speakerAppearsInVideosPlural', {
              name: speaker.display_name,
              count: speaker.cross_video_matches.length,
            })
          : $t('transcript.speakerAppearsInVideos', {
              name: speaker.display_name,
              count: speaker.cross_video_matches.length,
            })}
      </span>
      <div class="compact-controls">
        <button
          class="info-btn-consistent"
          title={$t('transcript.clickForDetails')}
          on:click|stopPropagation={() => (speaker.showMatches = !speaker.showMatches)}
        >
          <InfoIcon size={12} />
        </button>
        <button
          class="dropdown-arrow"
          title={$t('transcript.showHideMatches')}
          on:click|stopPropagation={() => (speaker.showMatches = !speaker.showMatches)}
        >
          <svg
            width="10"
            height="10"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            class:rotated={speaker.showMatches}
          >
            <polyline points="6 9 12 15 18 9"></polyline>
          </svg>
        </button>
      </div>
    </div>

    {#if speaker.showMatches}
      <div class="compact-dropdown" transition:slide={{ duration: 200 }}>
        {#if speaker.cross_video_matches && speaker.cross_video_matches.length > 0}
          {@const visibleMatches = speaker.cross_video_matches.slice(0, 3)}
          {@const remainingMatches = speaker.cross_video_matches.slice(3, 8)}
          {@const remainingCount = speaker.cross_video_matches.length - 3}

          <div class="matches-help">
            {$t('transcript.filesWhereAppears', { name: speaker.display_name })}
          </div>
          <div class="compact-matches">
            <div class="matches-scroll-container">
              {#each visibleMatches as match, i (i)}
                <div
                  class="compact-match"
                  title={match.title || match.media_file_title || $t('transcript.unknownVideo')}
                >
                  <span class="match-text">
                    {(match.title || match.media_file_title || $t('transcript.unknownVideo'))
                      .length > 35
                      ? (
                          match.title ||
                          match.media_file_title ||
                          $t('transcript.unknownVideo')
                        ).substring(0, 35) + '...'
                      : match.title || match.media_file_title || $t('transcript.unknownVideo')}
                  </span>
                  <span class="match-confidence">
                    <MenuIcon name="check" size={10} />
                    {#if match.same_speaker}
                      {$t('transcript.currentVideo')}
                    {:else if match.confidence}
                      <bdi dir="ltr">{Math.round(match.confidence * 100)}%</bdi>
                    {:else}
                      {$t('transcript.profileMatch')}
                    {/if}
                  </span>
                </div>
              {/each}
            </div>

            {#if remainingCount > 0}
              <div class="more-matches-compact hover-container">
                <span class="more-matches-text">
                  {$t('transcript.moreMatches', { count: remainingCount })}
                </span>
                <div class="hover-popup">
                  {#each remainingMatches as match, i (i)}
                    <div class="popup-match">
                      <span class="popup-match-text">
                        {match.title || match.media_file_title || $t('transcript.unknownVideo')}
                      </span>
                      <span class="popup-match-confidence">
                        <MenuIcon name="check" size={10} />
                        {#if match.same_speaker}
                          {$t('transcript.currentVideo')}
                        {:else if match.confidence}
                          <bdi dir="ltr">{Math.round(match.confidence * 100)}%</bdi>
                        {:else}
                          {$t('transcript.profileMatch')}
                        {/if}
                      </span>
                    </div>
                  {/each}
                </div>
              </div>
            {/if}
          </div>
        {/if}
      </div>
    {/if}
  </div>
{/if}

<style>
  .match-confidence {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-medium);
    color: var(--success-text);
  }

  /* Compact cross-video UI styles */
  .cross-video-compact {
    margin-top: var(--space-1);
    padding: var(--space-2);
    background-color: var(--background-main);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    font-size: var(--font-size-xs);
  }

  .compact-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    cursor: pointer;
    user-select: none;
  }

  .compact-text {
    color: var(--text-color);
    flex: 1;
    font-size: var(--font-size-xs);
  }

  .compact-controls {
    display: flex;
    align-items: center;
    gap: var(--space-1);
  }

  .info-btn-consistent,
  .dropdown-arrow {
    background: none;
    border: none;
    cursor: pointer;
    padding: var(--space-0-5);
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    transition: background-color var(--duration-base) ease;
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .info-btn-consistent:hover,
  .dropdown-arrow:hover {
    background-color: var(--border-color-soft);
  }

  .dropdown-arrow svg {
    transition: transform var(--duration-base) ease;
  }

  .dropdown-arrow svg.rotated {
    transform: rotate(180deg);
  }

  .compact-dropdown {
    margin-top: var(--space-2);
    padding-top: var(--space-2);
    border-top: 1px solid var(--border-color-soft);
  }

  .matches-help {
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    margin-bottom: var(--space-1);
    font-style: italic;
  }

  .compact-matches {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
  }

  .compact-match {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--space-0-5) var(--space-1-5);
    background-color: var(--background-alt);
    border: 1px solid var(--border-color-soft);
    border-radius: var(--radius-sm);
    font-size: var(--font-size-2xs);
    cursor: help;
    transition: background-color var(--duration-base) ease;
  }

  .compact-match:hover {
    background-color: var(--background-main);
    border-color: var(--border-color);
  }

  .match-text {
    flex: 1;
    color: var(--text-color);
  }

  .more-matches-compact {
    padding: var(--space-1) var(--space-1-5);
    text-align: center;
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    font-style: italic;
  }

  .hover-container {
    position: relative;
    display: inline-block;
  }

  .more-matches-text {
    cursor: pointer;
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-medium);
  }

  .more-matches-text:hover {
    text-decoration: underline;
  }

  .hover-popup {
    display: none;
    position: absolute;
    top: 100%;
    inset-inline-start: 50%;
    transform: translateX(-50%);
    background: var(--card-background);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-lg);
    z-index: var(--z-dropdown);
    min-width: 250px;
    max-width: 350px;
    padding: var(--space-2);
    margin-top: var(--space-1);
  }

  .hover-container:hover .hover-popup {
    display: block;
  }

  .popup-match {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: var(--space-1) var(--space-2);
    border-radius: var(--radius-sm);
    margin-bottom: var(--space-1);
    background: var(--surface-color);
  }

  .popup-match:last-child {
    margin-bottom: 0;
  }

  .popup-match-text {
    flex: 1;
    font-size: var(--font-size-xs);
    color: var(--text-color);
    margin-inline-end: var(--space-2);
  }

  .popup-match-confidence {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-medium);
    color: var(--success-text);
    white-space: nowrap;
  }

  /* Scrollable container for large match sets */
  .matches-scroll-container {
    max-height: 200px;
    overflow-y: auto;
    border: 1px solid var(--border-color-soft);
    border-radius: var(--radius-sm);
    padding: var(--space-1);
  }

  .matches-scroll-container::-webkit-scrollbar {
    width: 6px;
  }

  .matches-scroll-container::-webkit-scrollbar-track {
    background: var(--background-alt);
    border-radius: var(--radius-sm);
  }

  .matches-scroll-container::-webkit-scrollbar-thumb {
    background: var(--border-color);
    border-radius: var(--radius-sm);
  }

  .matches-scroll-container::-webkit-scrollbar-thumb:hover {
    background: var(--text-secondary);
  }
</style>
