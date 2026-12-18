<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { resolve } from '$app/paths';
  import type { SpeakerEditorEntry } from '$lib/types/speaker';
  import SpeakerBadge from '$components/transcriptCore/SpeakerBadge.svelte';
  import SpeakerIdentityHistory from '$components/speakers/SpeakerIdentityHistory.svelte';
  import SpeakerSuggestions from '$components/transcript/SpeakerSuggestions.svelte';
  import SpeakerCrossVideoMatches from '$components/transcript/SpeakerCrossVideoMatches.svelte';
  import { formatClock } from '$lib/utils/formatting';
  import { translateSpeakerLabel } from '$lib/i18n';
  import { t } from '$stores/locale';

  export let speaker: SpeakerEditorEntry;
  /** Palette position of this speaker's badge. */
  export let ordinal = 1;

  const dispatch = createEventDispatcher();

  // Helper function to translate speaker input placeholder
  function translatePlaceholder(placeholder: string | undefined, speakerName: string): string {
    if (!placeholder) return translateSpeakerLabel(speakerName);

    // Handle "Label SPEAKER_XX" pattern
    if (placeholder.startsWith('Label ')) {
      const label = placeholder.substring(6); // Remove "Label " prefix
      return $t('transcript.labelPlaceholder', { speaker: translateSpeakerLabel(label) });
    }

    // Handle "Suggested: Name" pattern
    if (placeholder.startsWith('Suggested: ')) {
      const name = placeholder.substring(11); // Remove "Suggested: " prefix
      return $t('transcript.suggestedPlaceholder', { name });
    }

    // Return as-is if it's a direct name suggestion
    return placeholder;
  }

  function handleSpeakerTimestampClick(
    startTime: number,
    segmentUuid: string | undefined,
    segmentIndex: number | undefined
  ) {
    // Seek the media player to this timestamp
    dispatch('segmentClick', { startTime });

    // Check if the target segment is already in the DOM
    const segmentElement = document.querySelector(`[data-segment-id="${segmentUuid}"]`);
    if (segmentElement) {
      segmentElement.scrollIntoView({ behavior: 'smooth', block: 'center' });
      // Add highlight flash animation
      segmentElement.classList.add('highlight-flash');
      setTimeout(() => segmentElement.classList.remove('highlight-flash'), 2000);
    } else {
      // Segment not loaded yet - dispatch loadUpTo event for targeted loading
      dispatch('loadUpTo', { targetIndex: segmentIndex, segmentUuid, startTime });
    }
  }
</script>

<div class="speaker-item">
  <div class="speaker-header">
    <span class="speaker-original">
      <SpeakerBadge {ordinal} label={translateSpeakerLabel(speaker.name)} size="sm" />
    </span>
    {#if speaker.predicted_gender && speaker.predicted_gender !== 'unknown'}
      <span
        class="gender-badge"
        title={$t('speaker.predictedGenderTooltip', {
          gender: speaker.predicted_gender,
          confidence: Math.round((speaker.attribute_confidence?.gender ?? 0) * 100),
        })}
      >
        {#if speaker.predicted_gender === 'male'}
          <svg
            class="gender-svg"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <circle cx="10" cy="14" r="7" /><line x1="15" y1="9" x2="21" y2="3" /><polyline
              points="15 3 21 3 21 9"
            />
          </svg>
          {$t('speakers.member.male')}
        {:else}
          <svg
            class="gender-svg"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <circle cx="12" cy="9" r="7" /><line x1="12" y1="16" x2="12" y2="23" /><line
              x1="9"
              y1="20"
              x2="15"
              y2="20"
            />
          </svg>
          {$t('speakers.member.female')}
        {/if}
      </span>
    {/if}
    <div class="speaker-input-wrapper">
      <!--
    Deliberately NO `on:focus` auto-fill here. This field used to write
    `speaker.suggested_name` into `speaker.display_name` the moment the
    input received focus whenever `is_high_confidence` was true — which
    fires on nothing more than tabbing or clicking into the field to
    look at it, not on an affirmative accept. Suggestions (LLM,
    profile-match, metadata) are never auto-applied — only the explicit
    chips below (`suggestions-dropdown`) or a same-name edit that Save
    commits do that, both of which are the one-click accept the rule
    still allows. The `suggested-high`/`suggested-medium` border colors
    and the greyed-out placeholder are enough of a visual hint without
    silently writing a value nobody clicked to accept.
  -->
      <input
        type="text"
        bind:value={speaker.display_name}
        placeholder={translatePlaceholder(speaker.input_placeholder, speaker.name)}
        title={$t('transcript.enterSpeakerName', {
          speaker: translateSpeakerLabel(speaker.name),
        })}
        class:suggested-high={speaker.is_high_confidence}
        class:suggested-medium={speaker.is_medium_confidence}
        data-speaker-id={speaker.uuid}
        on:input={() => {
          // Dispatch event to notify parent of speaker name change
          dispatch('speakerNameChanged', {
            speakerId: speaker.uuid,
            newName: speaker.display_name,
          });
        }}
      />
      {#if speaker.show_profile_badge}
        <!-- Links to the speakers-page profile view rather than being a
         dead-end badge — a labeled speaker's cross-recording profile
         (occurrences, avatar, verified voiceprint) lives there, not here. -->
        <a
          class="speaker-profile-badge"
          href={resolve('/speakers?tab=profiles')}
          title={$t('transcript.speakerHasProfile')}
        >
          <svg
            class="profile-icon"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path>
            <circle cx="12" cy="7" r="4"></circle>
          </svg>
          <span class="profile-text">{$t('transcript.profile')}</span>
        </a>
      {/if}
    </div>
  </div>

  <!-- Speaker Timestamp Links -->
  {#if speaker.segment_timestamps && speaker.segment_timestamps.length > 0}
    <div class="speaker-timestamps">
      {#each speaker.segment_timestamps as ts, i (i)}
        <button
          class="timestamp-link"
          title={$t('transcript.jumpToTimestampTitle', {
            time: formatClock(ts.start_time),
          })}
          on:click={() => handleSpeakerTimestampClick(ts.start_time, ts.uuid, ts.segment_index)}
        >
          {formatClock(ts.start_time)}
        </button>
      {/each}
      {#if (speaker.segment_count ?? 0) > speaker.segment_timestamps.length}
        <span class="timestamp-more">
          {(speaker.segment_count ?? 0) - speaker.segment_timestamps.length === 1
            ? $t('transcript.moreSegmentsSingular')
            : $t('transcript.moreSegments', {
                count: (speaker.segment_count ?? 0) - speaker.segment_timestamps.length,
              })}
        </span>
      {/if}
    </div>
  {/if}

  {#if speaker.uuid}
    <SpeakerIdentityHistory speakerUuid={speaker.uuid} />
  {/if}

  <div class="speaker-content-below">
    <SpeakerSuggestions bind:speaker on:speakerNameChanged on:speakerUpdate />
    <SpeakerCrossVideoMatches bind:speaker />
  </div>
</div>

<style>
  .speaker-item {
    padding: var(--space-4);
    background: var(--surface-color);
    border-radius: var(--radius-lg);
    border: 1px solid var(--border-color);
    margin-bottom: var(--space-1);
    display: flex;
    flex-direction: column;
  }

  .speaker-header {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    margin-bottom: var(--space-3);
  }

  .speaker-timestamps {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    margin-bottom: var(--space-2);
    flex-wrap: wrap;
  }

  .timestamp-link {
    font-family: 'SF Mono', 'Fira Code', 'Fira Mono', 'Roboto Mono', monospace;
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    padding: var(--space-0-5) var(--space-2);
    border-radius: var(--radius-xl);
    border: 1px solid var(--border-color);
    background: var(--surface-color);
    color: var(--primary-on-surface);
    cursor: pointer;
    transition: all var(--duration-fast) ease;
    line-height: 1.4;
  }

  .timestamp-link:hover {
    background: var(--primary-color);
    color: var(--text-on-solid);
    border-color: var(--primary-color);
    transform: scale(1.02);
    box-shadow: var(--shadow-md);
  }

  .timestamp-more {
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    font-style: italic;
    padding-top: 1px;
  }

  .speaker-content-below {
    margin-inline-start: 0;
    padding-inline-start: 0;
  }

  /* Matches .segment-speaker styling from transcript segments */
  .speaker-original {
    max-inline-size: 150px;
    min-inline-size: fit-content;
    flex-shrink: 0;
  }

  .speaker-input-wrapper {
    flex: 1;
    position: relative;
    min-width: 0; /* Allow flex shrinking */
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }

  .speaker-item input {
    flex: 1;
  }

  /* Embedding Suggestion Interface */

  .gender-badge {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-medium);
    padding: var(--space-0-5) var(--space-1-5);
    border-radius: var(--radius-pill);
    flex-shrink: 0;
    cursor: default;
    white-space: nowrap;
    background: var(--surface-hover);
    color: var(--text-secondary);
    border: 1px solid var(--border-color);
  }

  .gender-svg {
    width: 12px;
    height: 12px;
    flex-shrink: 0;
  }

  .speaker-profile-badge {
    background: var(--warning-solid);
    color: var(--text-on-warning);
    font-size: var(--font-size-2xs);
    font-weight: var(--font-weight-semibold);
    padding: var(--space-1) var(--space-2);
    border-radius: var(--radius-md);
    display: inline-flex;
    align-items: center;
    gap: var(--space-1-5);
    white-space: nowrap;
    box-shadow: var(--shadow-sm);
    flex-shrink: 0; /* Don't shrink the badge */
    text-decoration: none;
    cursor: pointer;
    transition:
      background var(--duration-fast) ease,
      transform var(--duration-fast) ease;
  }

  .speaker-profile-badge:hover {
    background: var(--warning-solid-hover);
    transform: scale(1.03);
  }

  .profile-icon {
    width: 14px;
    height: 14px;
    stroke-width: 2.5;
  }

  .profile-text {
    line-height: 1;
    font-weight: var(--font-weight-semibold);
  }

  @media (max-width: 768px) {
    .speaker-item {
      flex-direction: column;
      align-items: stretch;
    }

    .speaker-header {
      flex-wrap: wrap;
      gap: var(--space-1-5);
    }

    .speaker-original {
      font-size: var(--font-size-2xs);
      padding: var(--space-0-5) var(--space-1-5);
      min-width: auto;
    }

    .gender-badge {
      font-size: var(--font-size-2xs);
    }

    .speaker-input-wrapper {
      flex: 1 1 100%;
      width: 100%;
    }

    .speaker-profile-badge {
      font-size: var(--font-size-2xs);
      padding: var(--space-0-5) var(--space-1-5);
    }
  }
</style>
