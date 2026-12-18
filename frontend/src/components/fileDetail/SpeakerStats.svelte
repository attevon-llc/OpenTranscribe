<script>
  import { speakerVars } from '$lib/transcriptCore/speakerPalette';
  import { formatClock } from '$lib/utils/formatting';
  import { t } from '$stores/locale';
  import { translateSpeakerLabel } from '$lib/i18n';
  import EmptyState from '$components/ui/EmptyState.svelte';

  /**
   * The analytics the server sends: every key present, and `talk_time.by_speaker` already
   * ordered most talk time first with each speaker's share (`schemas/media.py`).
   * @typedef {{ speaker: string, seconds: number, percent: number }} SpeakerTalkTime
   * @typedef {object} OverallFileMetrics
   * @property {number} word_count
   * @property {number} duration_seconds
   * @property {{ by_speaker: SpeakerTalkTime[], total: number }} talk_time
   * @property {{ by_speaker: Record<string, number>, total: number }} interruptions
   * @property {{ by_speaker: Record<string, number>, total_turns: number }} turn_taking
   * @property {{ by_speaker: Record<string, number>, total: number }} questions
   */

  /** @type {OverallFileMetrics} */
  export let analytics;
  /** @type {Array<{name: string, display_name: string}>} */
  export let speakerList = [];
  /** Ordinal by analytics speaker key (`SPEAKER_00`), for the colour of each bar and dot. */
  export let speakerOrdinals = {};
  /** @type {boolean} */
  export let diarizationDisabled = false;

  /**
   * Safely get entries from an object with type safety
   * @template T
   * @param {Record<string, T> | null | undefined} obj - The object to get entries from
   * @returns {[string, T][]} Array of [key, value] pairs
   */
  function getObjectEntries(obj) {
    return Object.entries(obj || {});
  }

  /**
   * Create reactive mapping of speaker keys to display names
   * This will automatically update when speakerList changes
   */
  $: speakerDisplayNameMap = speakerList.reduce((map, speaker) => {
    map[speaker.name] = speaker.display_name || speaker.name;
    return map;
  }, /** @type {Record<string, string>} */ ({}));

  /**
   * Get display name for a speaker (maps SPEAKER_XX to user-assigned names or translated labels)
   * @param {string} speakerKey - The speaker key from analytics (e.g., "SPEAKER_01")
   * @returns {string} - Display name, translated label, or original key if not found
   */
  function getSpeakerDisplayName(speakerKey) {
    // First check if there's a user-assigned display name
    // The map falls back to the raw SPEAKER_XX key for unnamed speakers, so the label is
    // translated on the way out; a user-assigned name passes through unchanged.
    return translateSpeakerLabel(speakerDisplayNameMap[speakerKey] || speakerKey);
  }

  /**
   * The speaker's mark colour: its ordinal's tone, the same as in the transcript.
   * @param {string} speakerKey - The speaker key from analytics (e.g., "SPEAKER_01")
   * @returns {string} - A CSS colour value (a theme variable)
   */
  function getSpeakerBgColor(speakerKey) {
    return speakerVars(speakerOrdinals[speakerKey] ?? 1)['--sp-mark'];
  }
</script>

<div class="speaker-stats compact-layout">
  <!-- Analytics Overview Cards -->
  <div class="analytics-overview">
    <div class="overview-card">
      <div class="card-icon">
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
          <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
        </svg>
      </div>
      <div class="card-content">
        <div class="card-value">{analytics.word_count || 0}</div>
        <div class="card-label">{$t('stats.words')}</div>
      </div>
    </div>

    <div class="overview-card">
      <div class="card-icon">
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
          <circle cx="12" cy="12" r="10" />
          <polyline points="12,6 12,12 16,14" />
        </svg>
      </div>
      <div class="card-content">
        <div class="card-value">{formatClock(analytics.duration_seconds || 0)}</div>
        <div class="card-label">{$t('common.duration')}</div>
      </div>
    </div>

    {#if !diarizationDisabled}
      <div class="overview-card">
        <div class="card-icon">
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
            <path d="M8 7a4 4 0 1 0 8 0 4 4 0 0 0-8 0z" />
            <path d="M6 21v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2" />
          </svg>
        </div>
        <div class="card-content">
          <div class="card-value">
            {analytics.talk_time.by_speaker.length}
          </div>
          <div class="card-label">{$t('stats.speakers')}</div>
        </div>
      </div>

      {#if analytics.interruptions?.total > 0}
        <div class="overview-card">
          <div class="card-icon">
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
              <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" />
            </svg>
          </div>
          <div class="card-content">
            <div class="card-value">{analytics.interruptions.total}</div>
            <div class="card-label">{$t('stats.interruptions')}</div>
          </div>
        </div>
      {/if}
    {/if}
  </div>

  {#if analytics.talk_time.total > 0}
    {#if !diarizationDisabled}
      <!-- Compact Talk Time Section -->
      <div class="section-compact">
        <h3 class="section-title">
          <span class="section-icon">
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
              <path d="M3 3v18h18" />
              <path d="M18.7 8l-5.1 5.2-2.8-2.7L7 14.3" />
            </svg>
          </span>
          {$t('stats.talkTimeDistribution')}
        </h3>

        <!-- Large Horizontal Bar Chart -->
        <div class="talk-time-bar-large">
          {#each analytics.talk_time.by_speaker as { speaker: speakerName, seconds: time, percent } (speakerName)}
            <div
              class="speaker-segment-large"
              style="
              width: {percent}%;
              background-color: {getSpeakerBgColor(speakerName)};
            "
              title="{getSpeakerDisplayName(speakerName)}: {formatClock(time)} ({percent.toFixed(
                1
              )}%)"
            ></div>
          {/each}
        </div>

        <!-- Combined Speaker Data Chips -->
        <div class="speaker-chips-grid">
          {#each analytics.talk_time.by_speaker as { speaker: speakerName, seconds: time, percent } (speakerName)}
            {@const speakerTurns = analytics.turn_taking?.by_speaker?.[speakerName] || 0}
            <div class="speaker-chip">
              <div class="chip-header">
                <div
                  class="speaker-dot-large"
                  style="background-color: {getSpeakerBgColor(speakerName)};"
                ></div>
                <span class="speaker-name-chip">{getSpeakerDisplayName(speakerName)}</span>
              </div>
              <div class="chip-stats">
                <div class="stat-item">
                  <span class="stat-value">{formatClock(time)}</span>
                  <span class="stat-label">{$t('stats.time')}</span>
                </div>
                <div class="stat-item">
                  <span class="stat-value" dir="ltr">
                    {percent.toFixed(1)}%
                  </span>
                  <span class="stat-label">{$t('stats.share')}</span>
                </div>
                {#if analytics.turn_taking?.total_turns > 0}
                  <div class="stat-item">
                    <span class="stat-value">{speakerTurns}</span>
                    <span class="stat-label">
                      {speakerTurns === 1 ? $t('stats.turn') : $t('stats.turns')}
                    </span>
                  </div>
                {/if}
              </div>
            </div>
          {/each}
        </div>
      </div>

      <!-- Additional Metrics Row -->
      {#if analytics.interruptions?.total > 0 || analytics.questions?.total > 0}
        <div class="additional-metrics-row">
          {#if analytics.interruptions?.total > 0}
            <div class="metric-section">
              <h4 class="metric-title">
                <span class="metric-icon">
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
                    <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" />
                  </svg>
                </span>
                {$t('stats.interruptions')}
              </h4>
              <div class="metric-list">
                {#each getObjectEntries(analytics.interruptions.by_speaker) as [speakerName, count] (speakerName)}
                  <div class="metric-item">
                    <div class="metric-speaker">
                      <div
                        class="speaker-dot"
                        style="background-color: {getSpeakerBgColor(speakerName)};"
                      ></div>
                      <span class="speaker-name-small">{getSpeakerDisplayName(speakerName)}</span>
                    </div>
                    <span class="metric-value">{count}</span>
                  </div>
                {/each}
              </div>
            </div>
          {/if}

          {#if analytics.questions?.total > 0}
            <div class="metric-section">
              <h4 class="metric-title">
                <span class="metric-icon">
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
                    <circle cx="12" cy="12" r="10" />
                    <path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
                    <circle cx="12" cy="17" r="0.5" />
                  </svg>
                </span>
                {$t('stats.questions')}
              </h4>
              <div class="metric-list">
                {#each getObjectEntries(analytics.questions.by_speaker) as [speakerName, count] (speakerName)}
                  <div class="metric-item">
                    <div class="metric-speaker">
                      <div
                        class="speaker-dot"
                        style="background-color: {getSpeakerBgColor(speakerName)};"
                      ></div>
                      <span class="speaker-name-small">{getSpeakerDisplayName(speakerName)}</span>
                    </div>
                    <span class="metric-value">{count}</span>
                  </div>
                {/each}
              </div>
            </div>
          {/if}
        </div>
      {/if}
    {/if}
  {:else}
    <EmptyState title={$t('stats.noAnalytics')} padding="1rem" />
  {/if}
</div>

<style>
  .speaker-stats.compact-layout {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    background-color: var(--surface-color);
    border-radius: var(--radius-lg);
    padding: var(--space-4);
    box-shadow: var(--shadow-sm);
  }

  /* Analytics Overview Cards */
  .analytics-overview {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
    gap: var(--space-3);
    margin-bottom: var(--space-2);
  }

  .overview-card {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    background: var(--background-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-3);
    transition: all var(--duration-base) ease;
  }

  .overview-card:hover {
    border-color: var(--primary-color);
    transform: scale(1.02);
  }

  .card-icon {
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--primary-on-surface);
    flex-shrink: 0;
  }

  .card-icon svg {
    width: 16px;
    height: 16px;
  }

  .card-content {
    display: flex;
    flex-direction: column;
    gap: var(--space-0-5);
    min-width: 0;
  }

  .card-value {
    font-size: var(--font-size-xl);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    line-height: 1.2;
  }

  .card-label {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    line-height: 1;
  }

  /* Compact Sections */
  .section-compact {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .section-title {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    margin: 0;
  }

  .section-icon {
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--primary-on-surface);
  }

  .section-icon svg {
    width: 14px;
    height: 14px;
  }

  /* Large Talk Time Bar */
  .talk-time-bar-large {
    display: flex;
    width: 100%;
    height: 24px;
    border-radius: var(--radius-2xl);
    overflow: hidden;
    box-shadow: var(--shadow-md);
    margin: var(--space-3) 0 var(--space-4) 0;
    border: 1px solid var(--border-color);
  }

  .speaker-segment-large {
    height: 100%;
    transition: all var(--duration-base) ease;
    cursor: pointer;
  }

  .speaker-segment-large:hover {
    opacity: 0.85;
    transform: scaleY(1.1);
  }

  /* Speaker Data Chips Grid */
  .speaker-chips-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: var(--space-3);
  }

  .speaker-chip {
    background: var(--background-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    padding: var(--space-3);
    transition: all var(--duration-base) ease;
  }

  .speaker-chip:hover {
    border-color: var(--primary-color);
    box-shadow: var(--shadow-md);
    transform: scale(1.02);
  }

  .chip-header {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin-bottom: var(--space-2);
  }

  .speaker-dot-large {
    width: 16px;
    height: 16px;
    border-radius: var(--radius-round);
    flex-shrink: 0;
  }

  .speaker-name-chip {
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
    font-size: var(--font-size-body);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex: 1;
    min-width: 0;
  }

  .chip-stats {
    display: flex;
    justify-content: space-between;
    gap: var(--space-3);
  }

  .stat-item {
    display: flex;
    flex-direction: column;
    align-items: center;
    flex: 1;
  }

  .stat-value {
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    font-size: var(--font-size-body);
    line-height: 1.2;
  }

  .stat-label {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    margin-top: var(--space-0-5);
  }

  /* Additional Metrics Row */
  .additional-metrics-row {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: var(--space-3);
    margin-top: var(--space-3);
  }

  .metric-section {
    background: var(--background-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-3);
  }

  .metric-title {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    margin: 0 0 var(--space-2) 0;
  }

  .metric-icon {
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--text-secondary);
  }

  .metric-icon svg {
    width: 12px;
    height: 12px;
  }

  .metric-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .metric-item {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: var(--font-size-sm);
    padding: var(--space-1) 0;
  }

  .metric-speaker {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    flex: 1;
    min-width: 0;
  }

  .speaker-dot {
    width: 6px;
    height: 6px;
    border-radius: var(--radius-round);
    flex-shrink: 0;
  }

  .speaker-name-small {
    color: var(--text-color);
    font-weight: var(--font-weight-medium);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .metric-value {
    color: var(--text-secondary);
    font-weight: var(--font-weight-medium);
    flex-shrink: 0;
  }

  @media (max-width: 768px) {
    .speaker-stats.compact-layout {
      padding: var(--space-3);
    }

    .analytics-overview {
      grid-template-columns: repeat(auto-fit, minmax(100px, 1fr));
      gap: var(--space-2);
    }

    .overview-card {
      padding: var(--space-2);
    }

    .card-value {
      font-size: var(--font-size-base);
    }

    .card-label {
      font-size: var(--font-size-xs);
    }

    .speaker-chips-grid {
      grid-template-columns: 1fr;
    }

    .chip-stats {
      gap: var(--space-2);
    }

    .additional-metrics-row {
      grid-template-columns: 1fr;
    }
  }

  @media (max-width: 480px) {
    .analytics-overview {
      grid-template-columns: repeat(2, 1fr);
    }

    .card-icon svg {
      width: 14px;
      height: 14px;
    }

    .section-title {
      font-size: var(--font-size-md);
    }

    .talk-time-bar-large {
      height: 20px;
      border-radius: var(--radius-xl);
    }

    .speaker-chip {
      padding: var(--space-2);
    }

    .chip-stats {
      flex-direction: column;
      gap: var(--space-1-5);
    }

    .stat-item {
      flex-direction: row;
      justify-content: space-between;
    }
  }
</style>
