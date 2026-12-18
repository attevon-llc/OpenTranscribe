<script lang="ts">
  import { onMount } from 'svelte';
  import { createEventDispatcher } from 'svelte';
  import type { SummaryData } from '$lib/types/summary';
  import type { SummaryPrompt } from '$lib/api/prompts';
  import { PromptsApi } from '$lib/api/prompts';
  import { t } from '$stores/app/locale';
  import { settingsModalStore } from '$stores/settings/settingsModalStore';
  import Spinner from '$components/ui/Spinner.svelte';
  import FrozenNote from '$components/legalHold/FrozenNote.svelte';
  import { fileFrozen } from '$lib/legalHold/fileHoldContext';

  export let summary: SummaryData | null;
  export let generating: boolean = false;
  export let llmAvailable: boolean = false;
  export let llmSettingsUnavailable: boolean = false;
  export let canRetry: boolean = false;
  export let summaryStatus: string = 'pending';
  export let canGenerate: boolean = true;
  export let summaryEnabledSystem: boolean = true;

  // A held file's summary is frozen (legal-hold design notes): generate, retry and regenerate
  // stay visible, disabled, with the reason printed in this row.
  const frozen = fileFrozen();

  const dispatch = createEventDispatcher<{
    generateSummary: void;
    retrySummary: void;
    regenerateWithPrompt: { promptUuid: string | null };
    openSettings: void;
  }>();

  // The summary dialog sits above Settings, so it has to be closed for the page to be seen.
  function openAiSettings() {
    settingsModalStore.open('llm-provider');
    dispatch('openSettings');
  }

  let availablePrompts: SummaryPrompt[] = [];
  let selectedPromptUuid: string | null = null;
  let loadingPrompts = false;

  async function fetchPrompts() {
    loadingPrompts = true;
    try {
      availablePrompts = await PromptsApi.getAllPrompts();
    } catch (err: unknown) {
      console.error('Error fetching prompts:', err);
    } finally {
      loadingPrompts = false;
    }
  }

  function handleRegenerateWithPrompt() {
    dispatch('regenerateWithPrompt', { promptUuid: selectedPromptUuid });
  }

  onMount(() => {
    void fetchPrompts();
  });
</script>

<div class="summary-actions">
  {#if $frozen}
    <FrozenNote id="summary-frozen-note" />
  {/if}
  {#if !summary && summaryStatus === 'disabled'}
    <div class="disabled-badge">
      <svg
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
        <line x1="4.93" y1="4.93" x2="19.07" y2="19.07" />
      </svg>
      {$t('summary.statusDisabled')}
    </div>
    {#if canGenerate}
      <button
        class="action-button primary"
        on:click={() => dispatch('generateSummary')}
        disabled={generating || $frozen}
        aria-describedby={$frozen ? 'summary-frozen-note' : undefined}
      >
        {#if generating}
          <Spinner size="small" color="currentColor" />
          {$t('summary.generatingSummary')}
        {:else}
          {$t('summary.generateAnyway')}
        {/if}
      </button>
    {:else if !summaryEnabledSystem}
      <span class="admin-hint">{$t('summary.adminEnableHint')}</span>
    {/if}
  {:else if !summary && llmAvailable && summaryStatus === 'pending'}
    <button
      class="action-button primary"
      on:click={() => dispatch('generateSummary')}
      disabled={generating || $frozen}
      aria-describedby={$frozen ? 'summary-frozen-note' : undefined}
    >
      {#if generating}
        <Spinner size="small" color="currentColor" />
        {$t('summary.generatingSummary')}
      {:else}
        <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
          <path
            d="M8 4a.5.5 0 0 1 .5.5v3h3a.5.5 0 0 1 0 1h-3v3a.5.5 0 0 1-1 0v-3h-3a.5.5 0 0 1 0-1h3v-3A.5.5 0 0 1 8 4z"
          />
        </svg>
        {$t('summary.generateSummary')}
      {/if}
    </button>
  {:else if !summary && !llmAvailable && llmSettingsUnavailable && summaryStatus === 'pending'}
    <span class="admin-hint" data-testid="llm-settings-unavailable">
      {$t('llm.settingsUnavailable')}
    </span>
  {:else if !summary && !llmAvailable && summaryStatus === 'pending'}
    <span class="admin-hint">{$t('llm.featuresUnavailable')}</span>
    <!-- The status probe cannot tell "none configured" from "configured but unusable"; the link fixes both. -->
    <button
      type="button"
      class="hint-link"
      data-testid="open-ai-settings"
      on:click={openAiSettings}
    >
      {$t('chat.setup.openSettings')}
    </button>
  {:else if !summary && canRetry && (summaryStatus === 'failed' || summaryStatus === 'error')}
    <button
      class="action-button warning"
      on:click={() => dispatch('retrySummary')}
      disabled={generating || $frozen}
      aria-describedby={$frozen ? 'summary-frozen-note' : undefined}
    >
      {#if generating}
        <Spinner size="small" color="currentColor" />
        {$t('summary.retrying')}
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
        {$t('summary.retrySummaryGeneration')}
      {/if}
    </button>
  {:else if !summary && !canRetry && (summaryStatus === 'failed' || summaryStatus === 'error')}
    <span class="admin-hint">{$t('summary.retryUnavailableHint')}</span>
  {/if}

  <!-- Shown disabled, never hidden, when no AI provider is configured (plan decision D11). -->
  {#if summary}
    <div class="prompt-picker">
      <select
        class="prompt-select"
        bind:value={selectedPromptUuid}
        disabled={generating || loadingPrompts || $frozen || !llmAvailable}
        aria-describedby={llmAvailable ? undefined : 'summary-template-needs-llm'}
        title={$t('summary.selectPromptTooltip')}
      >
        <option value={null}>{$t('summary.useActivePrompt')}</option>
        {#each availablePrompts as prompt (prompt.uuid)}
          <option value={prompt.uuid}>
            {prompt.name}{prompt.is_system_default ? ` (${$t('summary.systemPrompt')})` : ''}
          </option>
        {/each}
      </select>
      <button
        class="action-button regenerate"
        on:click={handleRegenerateWithPrompt}
        disabled={generating || $frozen || !llmAvailable}
        aria-describedby={$frozen ? 'summary-frozen-note' : undefined}
        title={$t('summary.regenerateWithPromptTooltip')}
      >
        {#if generating}
          <Spinner size="small" color="currentColor" />
          {$t('summary.regenerating')}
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
          {$t('summary.regenerateWithPrompt')}
        {/if}
      </button>
      {#if !llmAvailable}
        <span
          class="admin-hint"
          id="summary-template-needs-llm"
          data-testid="template-picker-needs-llm"
        >
          {$t('llm.featuresUnavailable')}
        </span>
        <button
          type="button"
          class="hint-link"
          data-testid="open-ai-settings-from-picker"
          on:click={openAiSettings}
        >
          {$t('chat.setup.openSettings')}
        </button>
      {/if}
    </div>
  {/if}
</div>

<style>
  .summary-actions {
    display: flex;
    gap: var(--space-4);
    padding: var(--space-4);
    background-color: var(--bg-secondary);
    border-top: 1px solid var(--border-color);
    flex-wrap: wrap;
    align-items: center;
  }

  .action-button {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) var(--space-5);
    border: none;
    border-radius: var(--radius-md);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .action-button:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .action-button.primary {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
  }

  .action-button.primary:hover:not(:disabled) {
    background-color: var(--primary-on-surface);
  }

  .action-button.warning {
    background-color: var(--warning-solid);
    color: var(--text-on-warning);
  }

  .action-button.warning:hover:not(:disabled) {
    background-color: var(--warning-dark);
  }

  .action-button.regenerate {
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    padding: var(--space-2) var(--space-4);
    font-size: var(--font-size-md);
  }

  .action-button.regenerate:hover:not(:disabled) {
    background-color: var(--primary-on-surface);
  }

  .prompt-picker {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    flex: 1;
    min-width: 0;
  }

  .prompt-select {
    flex: 1;
    min-width: 0;
    cursor: pointer;
    padding-inline-end: var(--space-10);
  }

  .prompt-select:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .disabled-badge {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-4);
    border-radius: var(--radius-md);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
  }

  .admin-hint {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    font-style: italic;
  }

  .hint-link {
    background: none;
    border: none;
    padding: 0;
    font: inherit;
    font-size: var(--font-size-sm);
    color: var(--primary-on-surface);
    text-decoration: underline;
    cursor: pointer;
  }

  @media (max-width: 768px) {
    .summary-actions {
      flex-direction: column;
    }

    .prompt-picker {
      width: 100%;
    }
  }
</style>
