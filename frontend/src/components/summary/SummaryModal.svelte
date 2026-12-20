<script lang="ts">
  import { supportSessionGate } from '$stores/supportAccess/supportSession';
  import { createEventDispatcher } from 'svelte';
  import type { SummaryData, SummaryResponse } from '$lib/types/summary';
  import axiosInstance from '$lib/axios';
  import { isLLMAvailable } from '$stores/app/llmStatus';
  import { copyToClipboard } from '$lib/utils/clipboard';
  import { t } from '$stores/locale';
  import { getErrorMessage, getErrorStatus } from '$lib/utils/apiError';
  import { resolveSummaryKeyPath } from '$lib/utils/summaryKeyPath';
  import { requestSummaryExport } from '$lib/export/requestSummaryExport';
  import Spinner from '$components/ui/Spinner.svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';

  // Import smaller components
  import SummaryDisplay from './SummaryDisplay.svelte';
  import SummarySearch from './SummarySearch.svelte';
  import SummaryActions from './SummaryActions.svelte';
  import { fileFrozen } from '$lib/legalHold/fileHoldContext';
  import { isRecord } from '$lib/utils/typeGuards';

  // NOTE: despite the name, this is the file's UUID, not its integer id — every
  // real caller (`routes/files/[id]/+page.svelte`) passes `file.uuid`, and
  // `/files/{fileId}/summary` etc. below are UUID path params. Was mistyped
  // `number` (issue #462 caught it: the search-page caller had nothing to check
  // against, and a plain int file_id 400s every request here).
  export let fileId: string;
  export let fileName: string = '';
  export let isOpen: boolean = false;
  // Issue #462: when set (opened from a summary search hit), scroll to and highlight
  // this leaf once the summary loads, reusing the search box's own find/highlight
  // machinery below rather than a second one. `key_path` format:
  // `backend/app/services/search/summary_search.py::SummarySectionMatch`.
  export let scrollToKeyPath: string | null = null;

  // A held file's summary cannot be regenerated (legal-hold design notes).
  const frozen = fileFrozen();

  const dispatch = createEventDispatcher<{
    close: void;
    generateSummary: { fileId: string };
    reprocessSummary: { fileId: string };
    regenerateWithPrompt: { fileId: string; promptUuid: string | null };
  }>();

  let summary: SummaryData | null = null;
  let templateOutdated: boolean | null = null;
  let loading = false;
  let error: string | null = null;
  let generating = false;
  let summaryStatus: string = 'pending';
  let canRetry: boolean = false;
  let canGenerate: boolean = true;
  let summaryEnabledSystem: boolean = true;

  // Get LLM availability from centralized store
  let llmAvailable: boolean;
  $: llmAvailable = $isLLMAvailable;
  let llmSettingsUnavailable = false;

  // Search within summary
  let searchQuery = '';
  let currentMatchIndex = 0;
  let totalMatches = 0;
  // Set when a resolved scrollToKeyPath primes searchQuery while `loading` is still
  // true (SummaryDisplay isn't mounted yet, so there's nothing to scroll to). The
  // reactive block below fires the actual scroll once loading flips false.
  let pendingKeyPathScroll = false;

  $: if (isOpen && fileId) {
    void loadSummary();
  }

  $: if (searchQuery && summary) {
    totalMatches = countMatches(searchQuery, summary);
    currentMatchIndex = 0;
  } else {
    totalMatches = 0;
    currentMatchIndex = 0;
  }

  function flushPendingKeyPathScroll(isLoading: boolean, hasSummary: boolean) {
    if (isLoading || !pendingKeyPathScroll || !hasSummary) return;
    pendingKeyPathScroll = false;
    scrollToCurrentMatch();
  }

  $: flushPendingKeyPathScroll(loading, !!summary);

  async function loadSummary() {
    if (!fileId) return;

    loading = true;
    error = null;
    // A stale query/highlight from a previously-opened summary must not leak into
    // this one — this component instance is reused across opens.
    searchQuery = '';
    pendingKeyPathScroll = false;
    templateOutdated = null;

    try {
      // First, check summary status and LLM availability
      try {
        const statusResponse = await axiosInstance.get(`/files/${fileId}/summary-status`);

        if (statusResponse.status === 200) {
          const statusData = statusResponse.data;
          summaryStatus = statusData.summary_status;
          llmAvailable = statusData.llm_available;
          llmSettingsUnavailable = statusData.llm_settings_unavailable ?? false;
          canRetry = statusData.can_retry;
          canGenerate = statusData.can_generate ?? true;
          summaryEnabledSystem = statusData.summary_enabled_system ?? true;
        }
      } catch (statusErr) {
        console.warn('Failed to load summary status:', statusErr);
        // Continue with summary loading even if status check fails
      }

      // Then try to load the actual summary if it exists
      try {
        const response = await axiosInstance.get(`/files/${fileId}/summary`);
        const data: SummaryResponse = response.data;
        summary = data.summary_data;
        templateOutdated = data.template_outdated ?? null;

        if (scrollToKeyPath && summary) {
          const resolved = resolveSummaryKeyPath(summary, scrollToKeyPath);
          if (resolved) {
            // Using the leaf's own full text as the search term guarantees at least
            // one match (the leaf itself) regardless of how the backend's Postgres
            // full-text search matched it, so this doesn't need to replicate that
            // matching logic client-side.
            searchQuery = resolved;
            pendingKeyPathScroll = true;
          } else {
            console.warn('SummaryModal: could not resolve scrollToKeyPath', scrollToKeyPath);
          }
        }
      } catch (summaryErr: unknown) {
        if (getErrorStatus(summaryErr) === 404) {
          // No summary exists yet
          summary = null;
        } else {
          throw new Error(
            $t('summary.loadFailedDetail', {
              error: getErrorMessage(summaryErr, $t('summary.loadFailed')),
            }),
            { cause: summaryErr }
          );
        }
      }
    } catch (err) {
      error = err instanceof Error ? err.message : $t('summary.loadFailed');
      console.error('Error loading summary:', err);
    } finally {
      loading = false;
    }
  }

  async function generateSummary() {
    if (!fileId) return;

    generating = true;
    error = null;

    try {
      await axiosInstance.post(`/files/${fileId}/summarize`);

      // Poll for completion (simplified - you might want to use WebSockets)
      setTimeout(() => {
        void loadSummary();
      }, 5000);

      dispatch('generateSummary', { fileId });
    } catch (err) {
      error = getErrorMessage(err, $t('summary.startFailed'));
    } finally {
      generating = false;
    }
  }

  async function retryFailedSummary() {
    if (!fileId) return;

    generating = true;
    error = null;

    try {
      await axiosInstance.post(`/files/${fileId}/retry-summary`);

      // Poll for completion
      setTimeout(() => {
        void loadSummary();
      }, 5000);

      dispatch('generateSummary', { fileId });
    } catch (err) {
      error = getErrorMessage(err, $t('summary.retryFailed'));
    } finally {
      generating = false;
    }
  }

  function reprocessSummary() {
    if (!fileId) return;

    // Simply dispatch event to parent - parent handles everything
    dispatch('reprocessSummary', { fileId });
  }

  function regenerateWithPrompt(event: CustomEvent<{ promptUuid: string | null }>) {
    if (!fileId) return;
    dispatch('regenerateWithPrompt', { fileId, promptUuid: event.detail.promptUuid });
  }

  function countMatches(query: string, summaryData: SummaryData): number {
    if (!query.trim() || !summaryData) return 0;

    const searchTerm = query.toLowerCase();
    return countMatchesRecursive(summaryData, searchTerm);
  }

  function countMatchesRecursive(obj: unknown, searchTerm: string): number {
    if (!obj) return 0;

    let count = 0;

    if (typeof obj === 'string') {
      count += countInText(obj, searchTerm);
    } else if (Array.isArray(obj)) {
      obj.forEach((item) => {
        count += countMatchesRecursive(item, searchTerm);
      });
    } else if (isRecord(obj)) {
      // Skip metadata field
      Object.entries(obj).forEach(([key, value]) => {
        if (key !== 'metadata') {
          count += countMatchesRecursive(value, searchTerm);
        }
      });
    }

    return count;
  }

  function countInText(text: string, searchTerm: string): number {
    if (!text || !searchTerm) return 0;
    const escapedTerm = searchTerm.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const matches = text.toLowerCase().match(new RegExp(escapedTerm, 'g'));
    return matches ? matches.length : 0;
  }

  function cycleToNextMatch() {
    if (totalMatches > 0) {
      currentMatchIndex = (currentMatchIndex + 1) % totalMatches;
      scrollToCurrentMatch();
    }
  }

  function cycleToPreviousMatch() {
    if (totalMatches > 0) {
      currentMatchIndex = currentMatchIndex > 0 ? currentMatchIndex - 1 : totalMatches - 1;
      scrollToCurrentMatch();
    }
  }

  function scrollToCurrentMatch() {
    // Wait for the DOM to update with new highlighting
    setTimeout(() => {
      const currentMatch = document.querySelector(
        `[data-match-index="${currentMatchIndex}"].current-match`
      );
      if (currentMatch) {
        currentMatch.scrollIntoView({
          behavior: 'smooth',
          block: 'center',
          inline: 'nearest',
        });
      } else {
        // Fallback: find any current-match element
        const fallbackMatch = document.querySelector('.current-match');
        if (fallbackMatch) {
          fallbackMatch.scrollIntoView({
            behavior: 'smooth',
            block: 'center',
            inline: 'nearest',
          });
        }
      }
    }, 50);
  }

  function handleClose() {
    dispatch('close');
  }

  function handleSearchKeydown(event: CustomEvent<KeyboardEvent>) {
    // Handle other non-Enter keys if needed
    if (event.detail.key === 'Escape') {
      searchQuery = '';
    }
  }

  // ⚠️ There is deliberately NO consolidated-markdown serializer built here any more
  // (issue #885). This modal used to build the whole copied document from `summary` client
  // side, and it silently dropped the action-items and speaker-analysis sections that
  // `SummaryDisplay` below renders — a real bug, not a redaction bypass (the summary this
  // modal holds is already masked for this reader by `GET /files/{uuid}/summary`, issue
  // #465). It was also the LAST client-side re-serialization of server data left in the SPA
  // (see #673/#821 for the transcript's equivalent history). Both are fixed by asking the
  // server for a fresh render — `GET /files/{uuid}/summary/export` — same pattern as the
  // transcript modal's copy button.
  let copyStatus: 'idle' | 'copying' | 'copied' | 'failed' | 'empty' = 'idle';

  function settleCopyStatus(next: 'copied' | 'failed' | 'empty') {
    copyStatus = next;
    setTimeout(() => {
      copyStatus = 'idle';
    }, 2000);
  }

  /**
   * Resolved i18n strings the server renders into the exported document (translation-free
   * backend — see `requestSummaryExport.ts`).
   */
  function exportLabels() {
    return {
      title: $t('summary.modalTitle', { fileName }),
      executiveSummary: $t('summary.executiveSummary'),
      briefSummary: $t('summary.briefSummary'),
      majorTopics: $t('summary.majorTopics'),
      // Passing the LITERAL string '{participants}' (not a resolved name list) is
      // non-obvious but deliberate: the server substitutes the real, already-masked
      // participant names into this translated label template per topic, so the
      // interpolation has to happen after masking, not here.
      keyParticipants: $t('summary.keyParticipants', { participants: '{participants}' }),
      importanceHigh: $t('summary.importance.high'),
      importanceMedium: $t('summary.importance.medium'),
      importanceLow: $t('summary.importance.low'),
      actionItems: $t('summary.actionItems'),
      owner: $t('summary.owner'),
      dueDate: $t('summary.dueDate'),
      keyDecisions: $t('summary.keyDecisions'),
      speakerAnalysis: $t('summary.speakerAnalysis'),
      followUpItems: $t('summary.followUpItems'),
      disclaimer: buildDisclaimer(),
    };
  }

  /**
   * The AI disclaimer footer, fully resolved (the backend stays translation-free and
   * renders whatever string it is given). Only emitted when `summary.metadata` exists —
   * mirrors `build_summary_export`'s own check, so an empty disclaimer never appears alone.
   */
  function buildDisclaimer(): string {
    let disclaimer = $t('summary.aiDisclaimer');
    if (summary?.metadata) {
      disclaimer +=
        ' ' +
        $t('summary.generatedBy', {
          provider: summary.metadata.provider,
          model: summary.metadata.model,
        });
      if (summary.metadata.processing_time_ms) {
        disclaimer +=
          ' ' +
          $t('summary.processingTime', {
            time: (summary.metadata.processing_time_ms / 1000).toFixed(1),
          });
      }
    }
    return disclaimer;
  }

  async function handleCopy() {
    if (!summary || copyStatus === 'copying') return;
    copyStatus = 'copying';
    try {
      const { data } = await requestSummaryExport({ fileUuid: fileId, labels: exportLabels() });
      if (!data.trim()) {
        settleCopyStatus('empty');
        return;
      }
      await copyToClipboard(
        data,
        () => settleCopyStatus('copied'),
        () => settleCopyStatus('failed')
      );
    } catch (err) {
      // A refusal must stay a refusal — a local catch-and-serialize-anyway here would
      // reinstate the exact client-side serializer this fix removes.
      console.error('Error copying summary:', err);
      settleCopyStatus('failed');
    }
  }

  $: copyButtonText =
    copyStatus === 'copied'
      ? $t('summary.copied')
      : copyStatus === 'failed'
        ? $t('summary.copyFailed')
        : copyStatus === 'empty'
          ? $t('summary.noContent')
          : copyStatus === 'copying'
            ? $t('summary.copying')
            : $t('summary.copy');
</script>

<div class="summary-modal-wrapper">
  <BaseModal {isOpen} onClose={handleClose} size="2xl">
    <svelte:fragment slot="header">
      <h2 class="modal-title">{$t('summary.modalTitle', { fileName })}</h2>
      {#if summary}
        <div class="header-actions">
          {#if !$supportSessionGate.active}
            <button
              class="copy-button-header"
              class:copied={copyStatus === 'copied'}
              on:click={handleCopy}
              disabled={copyStatus === 'copying'}
              aria-label={$t('summary.copySummaryLabel')}
              title={copyStatus === 'copied'
                ? $t('summary.copiedToClipboard')
                : $t('summary.copySummaryMarkdown')}
            >
              {#if copyStatus === 'copied'}
                <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
                  <path
                    d="M10.97 4.97a.75.75 0 0 1 1.07 1.05l-3.99 4.99a.75.75 0 0 1-1.08.02L4.324 8.384a.75.75 0 1 1 1.06-1.06l2.094 2.093 3.473-4.425a.267.267 0 0 1 .02-.022z"
                  />
                </svg>
                {copyButtonText}
              {:else}
                <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
                  <path
                    d="M4 1.5H3a2 2 0 0 0-2 2V14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V3.5a2 2 0 0 0-2-2h-1v1h1a1 1 0 0 1 1 1V14a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V3.5a1 1 0 0 1 1-1h1v-1z"
                  />
                  <path
                    d="M9.5 1a.5.5 0 0 1 .5.5v1a.5.5 0 0 1-.5.5h-3a.5.5 0 0 1-.5-.5v-1a.5.5 0 0 1 .5-.5h3zm-3-1A1.5 1.5 0 0 0 5 1.5v1A1.5 1.5 0 0 0 6.5 4h3A1.5 1.5 0 0 0 11 2.5v-1A1.5 1.5 0 0 0 9.5 0h-3z"
                  />
                </svg>
                {copyButtonText}
              {/if}
            </button>
          {/if}

          <!-- Reprocess button when summary exists and LLM is available -->
          {#if llmAvailable}
            <button
              class="reprocess-button-header"
              on:click={reprocessSummary}
              disabled={generating || $frozen}
              aria-label={$t('summary.reprocessLabel')}
              aria-describedby={$frozen ? 'summary-frozen-note' : undefined}
              title={$frozen ? $t('holds.frozenControl') : $t('summary.regenerateSummaryTooltip')}
            >
              {#if generating}
                <Spinner size="small" />
              {:else}
                <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
                  <path
                    d="M11.534 7h3.932a.25.25 0 0 1 .192.41l-1.966 2.36a.25.25 0 0 1-.384 0l-1.966-2.36a.25.25 0 0 1 .192-.41zm-11 2h3.932a.25.25 0 0 0 .192-.41L2.692 6.23a.25.25 0 0 0-.384 0L.342 8.59A.25.25 0 0 0 .534 9z"
                  />
                  <path
                    fill-rule="evenodd"
                    d="M8 3c-1.552 0-2.94.707-3.857 1.818a.5.5 0 1 1-.771-.636A6.002 6.002 0 0 1 13.917 7H12.9A5.002 5.002 0 0 0 8 3zM3.1 9a5.002 5.002 0 0 0 8.757 2.182.5.5 0 1 1 .771.636A6.002 6.002 0 0 1 2.083 9H3.1z"
                  />
                </svg>
              {/if}
              {$t('summary.reprocess')}
            </button>
          {/if}
        </div>
      {/if}
    </svelte:fragment>

    {#if loading}
      <div class="loading-container">
        <Spinner size="large" />
        <p>{$t('summary.loading')}</p>
      </div>
    {:else if error}
      <div class="error-container">
        <div class="error-icon">
          <svg
            width="24"
            height="24"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" />
            <path d="M12 9v4" />
            <path d="m12 17 .01 0" />
          </svg>
        </div>
        <div class="error-message">
          <h3>{$t('summary.errorLoading')}</h3>
          <p>{error}</p>
        </div>
      </div>
    {:else}
      {#if summary}
        <SummarySearch
          bind:searchQuery
          {totalMatches}
          {currentMatchIndex}
          disabled={!summary}
          on:search={({ detail }) => (searchQuery = detail.query)}
          on:clearSearch={() => (searchQuery = '')}
          on:keydown={handleSearchKeydown}
          on:nextMatch={cycleToNextMatch}
          on:previousMatch={cycleToPreviousMatch}
        />
        <div class="summary-scroll-area">
          <SummaryDisplay {summary} {searchQuery} {currentMatchIndex} {templateOutdated} />
        </div>
        <div class="summary-actions-fixed">
          <SummaryActions
            {summary}
            {generating}
            {llmAvailable}
            {llmSettingsUnavailable}
            {canRetry}
            {summaryStatus}
            {canGenerate}
            {summaryEnabledSystem}
            on:generateSummary={generateSummary}
            on:retrySummary={retryFailedSummary}
            on:regenerateWithPrompt={regenerateWithPrompt}
            on:openSettings={handleClose}
          />
        </div>
      {:else}
        <SummaryActions
          {summary}
          {generating}
          {llmAvailable}
          {llmSettingsUnavailable}
          {canRetry}
          {summaryStatus}
          on:generateSummary={generateSummary}
          on:retrySummary={retryFailedSummary}
          on:regenerateWithPrompt={regenerateWithPrompt}
          on:openSettings={handleClose}
        />
      {/if}
    {/if}
  </BaseModal>
</div>

<style>
  /* Zero out BaseModal body padding for full-bleed layout matching TranscriptModal */
  .summary-modal-wrapper :global(.modal-body) {
    padding: 0 !important;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }

  .summary-scroll-area {
    flex: 1;
    overflow-y: auto;
    padding: var(--space-6);
    min-height: 0;
    -webkit-overflow-scrolling: touch;
  }

  .summary-actions-fixed {
    flex-shrink: 0;
    border-top: 1px solid var(--border-color);
    padding: var(--space-3) var(--space-6);
    padding-bottom: calc(var(--space-3) + env(safe-area-inset-bottom, 0px));
    background: var(--bg-primary);
  }

  .modal-title {
    margin: 0;
    font-size: var(--font-size-xl);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .header-actions {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    flex-shrink: 0;
  }

  .copy-button-header {
    transition: all var(--duration-base) ease;
  }

  .copy-button-header:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .copy-button-header:hover:not(:disabled) {
    background-color: var(--hover-color);
    color: var(--primary-on-surface);
    border-color: var(--primary-color);
  }

  .copy-button-header.copied {
    background-color: var(--success-bg);
    border-color: var(--success-color);
    color: var(--success-text);
  }

  .copy-button-header.copied:hover {
    background-color: var(--success-bg);
    border-color: var(--success-color);
    color: var(--success-text);
  }

  .reprocess-button-header {
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    padding: var(--space-2) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background-color: var(--bg-primary);
    color: var(--text-color);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .reprocess-button-header:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .reprocess-button-header:hover:not(:disabled) {
    background-color: var(--hover-color);
    border-color: var(--primary-color);
    color: var(--primary-on-surface);
  }

  .loading-container,
  .error-container {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    padding: var(--space-12);
    gap: var(--space-4);
  }

  .error-container {
    flex-direction: row;
    text-align: start;
  }

  .error-icon {
    font-size: var(--font-size-icon-lg);
    flex-shrink: 0;
  }

  .error-message h3 {
    margin: 0 0 var(--space-2) 0;
    color: var(--error-text);
  }

  .error-message p {
    margin: 0;
    color: var(--text-secondary);
  }

  @media (max-width: 768px) {
    .modal-title {
      font-size: var(--font-size-xl);
    }

    .header-actions {
      flex-wrap: wrap;
      gap: var(--space-2);
    }

    .copy-button-header,
    .reprocess-button-header {
      min-height: 44px;
      padding: var(--space-2) var(--space-2-5);
      font-size: var(--font-size-sm);
    }

    .summary-scroll-area {
      padding: var(--space-3);
    }

    .summary-actions-fixed {
      padding: var(--space-2) var(--space-3);
      padding-bottom: calc(var(--space-2) + env(safe-area-inset-bottom, 0px));
    }
  }
</style>
