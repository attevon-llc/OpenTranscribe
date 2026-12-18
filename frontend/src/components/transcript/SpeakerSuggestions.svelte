<script lang="ts">
  import { createEventDispatcher } from 'svelte';
  import { slide } from 'svelte/transition';
  import type { SpeakerEditorEntry } from '$lib/types/speaker';
  import { t } from '$stores/locale';

  export let speaker: SpeakerEditorEntry;

  const dispatch = createEventDispatcher();
</script>

<!-- Unified Suggestions Section -->
{#if speaker.show_suggestions_section}
  <div class="suggestions-section">
    <button
      class="suggestions-toggle"
      on:click={() => (speaker.showSuggestions = !speaker.showSuggestions)}
      title={$t('transcript.viewAvailableSuggestions')}
    >
      <svg
        width="12"
        height="12"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        class:rotated={speaker.showSuggestions}
      >
        <polyline points="6 9 12 15 18 9"></polyline>
      </svg>
      {speaker.total_suggestions !== 1
        ? $t('transcript.suggestionsCountPlural', {
            count: speaker.total_suggestions,
          })
        : $t('transcript.suggestionsCount', { count: speaker.total_suggestions })}
      {#if !speaker.display_name}
        <span class="expand-hint">{$t('transcript.clickToExpand')}</span>
      {/if}
    </button>

    {#if speaker.showSuggestions}
      <div class="suggestions-dropdown" transition:slide={{ duration: 200 }}>
        <!-- Horizontal chip layout -->
        <div class="suggestion-chips-container">
          {#if speaker.metadata_hints && speaker.metadata_hints.length > 0}
            <div class="chip-row">
              <span class="chip-label metadata-label">
                {$t('transcript.metadataHints')}
              </span>
              <div class="chips-wrap">
                {#each speaker.metadata_hints.slice(0, 4) as hint, i (i)}
                  <button
                    class="suggestion-chip metadata-chip"
                    on:click={() => {
                      speaker.display_name = hint.name;
                      dispatch('speakerNameChanged', {
                        speakerId: speaker.uuid,
                        newName: hint.name,
                      });
                    }}
                    title="{$t('transcript.metadataHintTooltip')} ({hint.source})"
                  >
                    <svg
                      class="source-icon"
                      width="12"
                      height="12"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="2"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                    >
                      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                      <polyline points="14 2 14 8 20 8"></polyline>
                    </svg>
                    {hint.name}
                    {#if hint.role && hint.role !== 'unknown'}
                      <span class="chip-role">{hint.role}</span>
                    {/if}
                    <span class="chip-confidence" dir="ltr">
                      {Math.round(hint.confidence * 100)}%
                    </span>
                  </button>
                {/each}
              </div>
            </div>
          {/if}

          {#if speaker.has_llm_suggestion}
            <div class="chip-row">
              <span class="chip-label">{$t('transcript.aiSuggestion')}</span>
              <button
                class="suggestion-chip llm-chip"
                class:high-confidence={(speaker.confidence ?? 0) >= 0.75}
                class:medium-confidence={(speaker.confidence ?? 0) >= 0.5 &&
                  (speaker.confidence ?? 0) < 0.75}
                class:low-confidence={(speaker.confidence ?? 0) < 0.5}
                on:click={() => {
                  // Unlike the metadata/profile chips beside it, this one only
                  // mutated `speaker.display_name` in place and never told the
                  // parent — `speakerNamesChanged` never flipped true, so Save
                  // stayed disabled until the user separately typed into the
                  // input. One click was supposed to be enough.
                  speaker.display_name = speaker.suggested_name ?? '';
                  dispatch('speakerNameChanged', {
                    speakerId: speaker.uuid,
                    newName: speaker.suggested_name ?? '',
                  });
                }}
                title={speaker.suggestion_source === 'llm_analysis'
                  ? $t('transcript.aiSuggestedBasedOnContent')
                  : $t('transcript.aiSuggestedBasedOnSimilarity')}
              >
                {#if speaker.suggestion_source === 'llm_analysis'}
                  <svg
                    class="source-icon"
                    width="12"
                    height="12"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  >
                    <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
                    <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                    <line x1="12" y1="19" x2="12" y2="23" />
                    <line x1="8" y1="23" x2="16" y2="23" />
                  </svg>
                {:else}
                  <svg
                    class="source-icon"
                    width="12"
                    height="12"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  >
                    <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
                    <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                    <line x1="12" y1="19" x2="12" y2="23" />
                    <line x1="8" y1="23" x2="16" y2="23" />
                  </svg>
                {/if}
                {#if speaker.gender_alignment === 'match'}
                  <span class="alignment-dot match" title={$t('speaker.genderMatchesHint')}></span>
                {:else if speaker.gender_alignment === 'mismatch'}
                  <span class="alignment-dot mismatch" title={$t('speaker.genderConflictsHint')}
                  ></span>
                {/if}
                {speaker.suggested_name}
                <span class="chip-source-label">
                  {speaker.suggestion_source === 'llm_analysis'
                    ? $t('transcript.sourceContentAnalysis')
                    : $t('transcript.sourceVoiceSimilarity')}
                </span>
                <span class="chip-confidence" dir="ltr">
                  {Math.round((speaker.confidence ?? 0) * 100)}%
                </span>
              </button>
            </div>
          {/if}

          {#if speaker.profile_suggestions && speaker.profile_suggestions.length > 0}
            <div class="chip-row">
              <span class="chip-label profile-label">
                {$t('transcript.profileMatch')}
              </span>
              <div class="chips-wrap">
                {#each speaker.profile_suggestions.slice(0, 4) as suggestion, i (i)}
                  <button
                    class="suggestion-chip profile-chip"
                    class:high-confidence={suggestion.confidence >= 0.75}
                    class:medium-confidence={suggestion.confidence >= 0.5 &&
                      suggestion.confidence < 0.75}
                    class:low-confidence={suggestion.confidence < 0.5}
                    on:click={() => {
                      speaker.display_name = suggestion.name;
                      dispatch('speakerUpdate', {
                        speakerId: speaker.uuid,
                        newName: suggestion.name,
                      });
                    }}
                    title={suggestion.reason}
                  >
                    <svg
                      class="source-icon"
                      width="12"
                      height="12"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="2"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                    >
                      <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
                      <circle cx="12" cy="7" r="4" />
                    </svg>
                    {suggestion.name}
                    <span class="chip-confidence">
                      {suggestion.confidence_percentage}
                    </span>
                  </button>
                {/each}
              </div>
            </div>
          {/if}
        </div>
      </div>
    {/if}
  </div>
{/if}

<style>
  .suggestions-toggle {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    padding: var(--space-1) var(--space-2);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    color: var(--text-secondary);
    font-size: var(--font-size-xs);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    width: 100%;
    text-align: start;
  }

  .suggestions-toggle:hover {
    background: var(--surface-hover);
    color: var(--text-color);
  }

  .suggestions-toggle svg {
    transition: transform var(--duration-base) ease;
    flex-shrink: 0;
  }

  .suggestions-toggle svg.rotated {
    transform: rotate(180deg);
  }

  .suggestions-dropdown {
    margin-top: var(--space-1);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    background: var(--surface-color);
    padding: var(--space-1-5);
  }

  /* Unified Suggestions Section */
  .suggestions-section {
    margin-top: var(--space-1-5);
  }

  .expand-hint {
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    font-style: italic;
    margin-inline-start: var(--space-1);
  }

  /* Chip-based layout */
  .suggestion-chips-container {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .chip-row {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2);
  }

  .chip-label {
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-semibold);
    color: var(--text-secondary);
    min-width: 35px;
    padding-top: var(--space-1);
    flex-shrink: 0;
  }

  .chips-wrap {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    align-items: center;
    flex: 1;
  }

  .suggestion-chip {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-1) var(--space-2);
    border: none;
    border-radius: var(--radius-3xl);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    color: var(--text-on-solid);
    white-space: nowrap;
  }

  .suggestion-chip:hover {
    transform: scale(1.02);
    box-shadow: var(--shadow-md);
  }

  .suggestion-chip.llm-chip {
    background: var(--primary-color);
  }

  .suggestion-chip.llm-chip:hover {
    background: var(--primary-color);
  }

  /* Profile chip: the amber warning fill, labelled with the dark on-warning text */
  .suggestion-chip.profile-chip.high-confidence,
  .suggestion-chip.profile-chip.medium-confidence,
  .suggestion-chip.profile-chip.low-confidence {
    background: var(--warning-solid);
    color: var(--text-on-warning);
  }

  .suggestion-chip.profile-chip.high-confidence:hover,
  .suggestion-chip.profile-chip.medium-confidence:hover,
  .suggestion-chip.profile-chip.low-confidence:hover {
    background: var(--warning-solid-hover);
  }

  .chip-label.profile-label {
    color: var(--warning-text);
    font-weight: var(--font-weight-semibold);
  }

  .chip-confidence {
    font-size: var(--font-size-2xs);
    background: color-mix(in srgb, var(--text-on-solid) 25%, transparent);
    padding: var(--space-0-5) var(--space-1);
    border-radius: var(--radius-lg);
    font-weight: var(--font-weight-semibold);
  }

  .source-icon {
    width: 12px;
    height: 12px;
    margin-inline-end: var(--space-1);
    opacity: 0.9;
    stroke: var(--text-on-solid);
    fill: none;
  }

  .metadata-chip {
    background: rgba(var(--accent-rgb), 0.1);
    color: var(--text-color);
    border: 1px solid rgba(var(--accent-rgb), 0.3);
  }

  .metadata-chip:hover {
    background: rgba(var(--accent-rgb), 0.2);
  }

  .metadata-label {
    color: var(--text-secondary);
  }

  .chip-role {
    font-size: var(--font-size-2xs);
    opacity: 0.7;
    text-transform: capitalize;
    font-style: italic;
  }

  /* The suggestion's source, always visible on the chip — not only in its
     hover tooltip. Distinguishing "content analysis" from "voice profile"
     from "voice similarity" matters for deciding whether to trust a
     suggestion, and a tooltip is invisible to touch and keyboard use. */
  .chip-source-label {
    font-size: var(--font-size-2xs);
    opacity: 0.85;
    font-style: italic;
    white-space: nowrap;
  }

  .alignment-dot {
    display: inline-block;
    width: 6px;
    height: 6px;
    border-radius: var(--radius-round);
    flex-shrink: 0;
  }

  .alignment-dot.match {
    background: var(--success-color);
  }

  .alignment-dot.mismatch {
    background: var(--warning-color);
  }
</style>
