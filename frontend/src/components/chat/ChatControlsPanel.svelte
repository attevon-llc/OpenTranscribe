<!--
  ChatControlsPanel.svelte — per-conversation behaviour, from the header gear.

  Scoped to ONE conversation on purpose. Turning context off or pinning a
  different system prompt is usually something you want for the thing you're
  working on right now, not a permanent change to how chat behaves — the
  account-wide equivalents live in Settings → Chat.
-->
<script lang="ts">
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { SEARCH_MODE_KEYS } from '$lib/i18n/keyMaps';
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/locale';
  import { clickOutside } from '$lib/actions/clickOutside';
  import { focusTrap } from '$lib/actions/focusTrap';
  import ModelSwitcher from './ModelSwitcher.svelte';
  import RangeSlider from '$components/ui/RangeSlider.svelte';
  import { LLMSettingsApi } from '$lib/api/llmSettings';
  import { getAnswerBudget } from '$lib/api/chatApi';
  import { capabilities, isCapabilityEnabled } from '$stores/capabilities';
  import type { ReasoningOffSwitch } from '$lib/api/llmSettings';
  import type { AnswerBudget, ConversationSettings, SearchMode } from '$lib/types/chat';

  export let isOpen = false;
  export let settings: ConversationSettings = {};
  /** Resolved use-context (conversation override, else the user default). */
  export let useContext = true;
  export let disabled = false;
  /** Conversation's pinned LLM config uuid (null follows the account default). */
  export let llmConfigUuid: string | null = null;
  /** The gear button — so its click doesn't count as "outside" and re-close us. */
  export let triggerEl: HTMLElement | null = null;

  const dispatch = createEventDispatcher<{
    change: Partial<ConversationSettings>;
    model: string | null;
    close: void;
  }>();

  const SEARCH_MODES: SearchMode[] = ['hybrid', 'semantic', 'keyword'];

  let systemPromptDraft = '';
  let promptDirty = false;

  $: if (isOpen && !promptDirty) {
    systemPromptDraft = settings.system_prompt ?? '';
  }

  $: temperature = settings.temperature ?? 0.3;
  $: searchMode = settings.search_mode ?? 'hybrid';

  /**
   * The model's MEASURED reasoning off-switch (issue #64).
   *
   * Null until the server answers, and null whenever the server has no verdict
   * — both render nothing, which is the point: a provider accepting a "no
   * reasoning" parameter is not evidence the model obeys it, so the control
   * exists only where a probe proved it does. On the measured gemma-4-e4b this
   * reports `'absent'` and no toggle appears, because a switch that silently
   * does nothing is worse than a missing one.
   */
  let reasoningOffSwitch: ReasoningOffSwitch | null = null;
  let reasoningLoadedFor: string | null | undefined = undefined;
  $: reasoningSupported = reasoningOffSwitch === 'works';
  $: reasoningOn = settings.reasoning !== false;

  // Both the picker and the reasoning verdicts come from the per-user
  // configurations list, whose router is unmounted without this capability.
  $: userLlmSettings = isCapabilityEnabled($capabilities, 'llm.user_settings');

  async function loadReasoningCapability(pinned: string | null): Promise<void> {
    reasoningLoadedFor = pinned;
    if (!userLlmSettings) {
      reasoningOffSwitch = null;
      return;
    }
    try {
      const data = await LLMSettingsApi.getUserConfigurations();
      const uuid = pinned ?? data.active_configuration_id ?? null;
      reasoningOffSwitch = uuid ? data.reasoning_off_switch?.[uuid] ?? null : null;
    } catch {
      // A capability lookup must never break the panel: no verdict, no control,
      // and every other setting still works.
      reasoningOffSwitch = null;
    }
  }

  $: if (isOpen && reasoningLoadedFor !== llmConfigUuid) {
    void loadReasoningCapability(llmConfigUuid);
  }

  /**
   * The reply budget for the model in play: what an unset conversation sends, and the
   * ceiling a larger override is clamped to. Shown rather than applied silently — an
   * invisible clamp is how a `max_tokens` of 8192 once capped four evaluation runs.
   * Null (unknown) falls back to the generic "Default" label and the schema's bound.
   */
  const MAX_TOKENS_SCHEMA_LIMIT = 200000;
  let answerBudget: AnswerBudget | null = null;
  let budgetLoadedFor: string | null | undefined = undefined;

  async function loadAnswerBudget(pinned: string | null): Promise<void> {
    budgetLoadedFor = pinned;
    try {
      const budget = await getAnswerBudget(pinned);
      if (budgetLoadedFor === pinned) answerBudget = budget;
    } catch {
      if (budgetLoadedFor === pinned) answerBudget = null;
    }
  }

  $: if (isOpen && budgetLoadedFor !== llmConfigUuid) {
    void loadAnswerBudget(llmConfigUuid);
  }

  $: maxTokensOverride = settings.max_tokens ?? null;
  $: maxTokensClamped =
    answerBudget !== null &&
    maxTokensOverride !== null &&
    maxTokensOverride > answerBudget.max_tokens;

  function toggleContext(): void {
    dispatch('change', { use_context: !useContext });
  }

  function commitPrompt(): void {
    promptDirty = false;
    dispatch('change', { system_prompt: systemPromptDraft.trim() || null });
  }

  /**
   * Escape closes the panel.
   *
   * Stopped from propagating so it doesn't also reach the page-level handler,
   * which uses Escape to stop an in-flight generation — closing a settings
   * panel should never cancel someone's answer.
   */
  function handleKeydown(event: KeyboardEvent): void {
    if (event.key === 'Escape') {
      event.stopPropagation();
      dispatch('close');
    }
  }
</script>

{#if isOpen}
  <div
    class="controls-panel"
    role="dialog"
    tabindex="-1"
    aria-modal="false"
    aria-label={$t('chat.controls.title')}
    use:focusTrap={{ enabled: isOpen }}
    use:clickOutside={{ enabled: isOpen, ignore: [triggerEl] }}
    on:click_outside={() => dispatch('close')}
    on:keydown={handleKeydown}
    data-testid="chat-controls-panel"
  >
    <div class="panel-header">
      <h2>{$t('chat.controls.title')}</h2>
      {#if promptDirty}
        <span
          class="dirty-indicator"
          role="img"
          aria-label={$t('common.unsavedChanges')}
          title={$t('common.unsavedChanges')}
        >
          <MenuIcon name="dot" size={10} />
        </span>
      {/if}
      <button
        type="button"
        class="close-btn"
        on:click={() => dispatch('close')}
        aria-label={$t('common.close')}
      >
        ×
      </button>
    </div>

    <div class="control-group">
      <label class="toggle-row">
        <input
          type="checkbox"
          checked={useContext}
          on:change={toggleContext}
          {disabled}
          data-testid="chat-use-context-toggle"
        />
        <span>
          <span class="toggle-label">{$t('chat.controls.useContext')}</span>
          <span class="toggle-hint">{$t('chat.controls.useContextHint')}</span>
        </span>
      </label>
    </div>

    <div class="control-group">
      <label class="field-label" for="chat-system-prompt">
        {$t('chat.controls.systemPrompt')}
      </label>
      <textarea
        id="chat-system-prompt"
        bind:value={systemPromptDraft}
        on:input={() => (promptDirty = true)}
        on:blur={commitPrompt}
        rows="4"
        maxlength="2000"
        placeholder={$t('chat.controls.systemPromptPlaceholder')}
        {disabled}
        data-testid="chat-system-prompt"></textarea>
      <span class="char-count">{systemPromptDraft.length} / 2000</span>
    </div>

    <div class="control-group">
      <RangeSlider
        id="chat-temperature"
        label={$t('chat.controls.temperature')}
        hint={$t('chat.controls.temperatureHint')}
        min={0}
        max={1}
        step={0.05}
        value={temperature}
        on:change={(e) =>
          dispatch('change', { temperature: Number((e.target as HTMLInputElement).value) })}
        {disabled}
        data-testid="chat-temperature"
      />
    </div>

    {#if userLlmSettings}
      <div class="control-group">
        <ModelSwitcher
          selectedUuid={llmConfigUuid}
          {disabled}
          on:change={(e) => dispatch('model', e.detail)}
        />
      </div>
    {/if}

    <div class="control-group">
      <label class="field-label" for="chat-search-mode">{$t('chat.controls.searchMode')}</label>
      <select
        id="chat-search-mode"
        value={searchMode}
        on:change={(e) =>
          dispatch('change', {
            search_mode: (e.target as HTMLSelectElement).value as SearchMode,
          })}
        disabled={disabled || !useContext}
        data-testid="chat-search-mode"
      >
        {#each SEARCH_MODES as mode (mode)}
          <option value={mode}>{$t(SEARCH_MODE_KEYS[mode])}</option>
        {/each}
      </select>
    </div>

    <!-- Collapsed by default: most people never need these, and the panel is
         friendlier without two extra numeric fields competing for attention. -->
    <details class="advanced">
      <summary data-testid="chat-advanced-toggle">{$t('chat.controls.advanced')}</summary>

      <!-- Rendered ONLY where the server measured a working off-switch for this
           model. Do not relax this condition to "the provider accepts the
           parameter": that is exactly what the measurement disproved. -->
      {#if reasoningSupported}
        <div class="control-group">
          <label class="toggle-row">
            <input
              type="checkbox"
              checked={reasoningOn}
              on:change={(e) =>
                dispatch('change', {
                  reasoning: (e.target as HTMLInputElement).checked ? null : false,
                })}
              {disabled}
              data-testid="chat-reasoning-toggle"
            />
            <span>
              <span class="toggle-label">{$t('chat.controls.reasoning')}</span>
              <span class="toggle-hint">{$t('chat.controls.reasoningHint')}</span>
            </span>
          </label>
        </div>
      {/if}

      <div class="control-group">
        <label class="field-label" for="chat-max-tokens">
          {$t('chat.controls.maxTokens')}
          <span class="value" data-testid="chat-max-tokens-value">
            {#if maxTokensOverride !== null}
              {maxTokensOverride.toLocaleString()}
            {:else if answerBudget}
              {$t('chat.controls.inherit')} · {answerBudget.default_tokens.toLocaleString()}
            {:else}
              {$t('chat.controls.inherit')}
            {/if}
          </span>
        </label>
        <div class="number-row">
          <input
            id="chat-max-tokens"
            type="number"
            min="256"
            max={answerBudget?.max_tokens ?? MAX_TOKENS_SCHEMA_LIMIT}
            step="256"
            placeholder={answerBudget
              ? String(answerBudget.default_tokens)
              : $t('chat.controls.inherit')}
            value={maxTokensOverride ?? ''}
            aria-describedby="chat-max-tokens-hint"
            on:change={(e) => {
              const raw = (e.target as HTMLInputElement).value.trim();
              dispatch('change', { max_tokens: raw === '' ? null : Number(raw) });
            }}
            {disabled}
            data-testid="chat-max-tokens"
          />
          {#if maxTokensOverride !== null}
            <button
              type="button"
              class="btn btn-secondary btn-sm"
              on:click={() => dispatch('change', { max_tokens: null })}
              {disabled}
              data-testid="chat-max-tokens-reset"
            >
              {$t('chat.controls.maxTokensReset')}
            </button>
          {/if}
        </div>
        <span id="chat-max-tokens-hint" class="range-hint">
          {#if answerBudget}
            <span class="hint-line" data-testid="chat-max-tokens-default">
              {$t('chat.controls.maxTokensDefault', {
                tokens: answerBudget.default_tokens.toLocaleString(),
                max: answerBudget.max_tokens.toLocaleString(),
                window: answerBudget.context_window.toLocaleString(),
              })}
            </span>
          {/if}
          {#if maxTokensClamped && answerBudget}
            <span class="hint-line clamped" role="status" data-testid="chat-max-tokens-clamped">
              {$t('chat.controls.maxTokensClamped', {
                max: answerBudget.max_tokens.toLocaleString(),
              })}
            </span>
          {/if}
          <span class="hint-line">{$t('chat.controls.maxTokensHint')}</span>
        </span>
      </div>

      <div class="control-group">
        <RangeSlider
          id="chat-top-p"
          label={$t('chat.controls.topP')}
          hint={$t('chat.controls.topPHint')}
          min={0}
          max={1}
          step={0.05}
          value={settings.top_p ?? 1}
          valueText={settings.top_p == null ? $t('chat.controls.inherit') : undefined}
          on:change={(e) =>
            dispatch('change', { top_p: Number((e.target as HTMLInputElement).value) })}
          {disabled}
          data-testid="chat-top-p"
        />
      </div>
    </details>
  </div>
{/if}

<style>
  .controls-panel {
    position: absolute;
    top: 3.25rem;
    inset-inline-end: 0.75rem;
    z-index: calc(var(--z-sticky) + 10);
    width: min(22rem, calc(100vw - 2rem));
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-2xl);
    background-color: var(--card-background);
    box-shadow: var(--shadow-lg);
    /* ⚠️ Without these the panel had NO bound at all — `max-height: none`,
       `overflow-y: visible`. Expanding "Advanced" takes it from ~610px to
       875px, and measured at 1440x{900,800,700} it ran past the viewport
       bottom by 87 / 187 / 247px with no scrollbar, so the last controls were
       simply unreachable. It is anchored 112px below the viewport top
       (navbar + the 3.25rem offset above), hence the subtraction.
       `overscroll-behavior` stops a scroll that reaches the end of the panel
       from chaining into the transcript thread behind it. */
    max-height: calc(100vh - var(--navbar-height) - 5rem);
    overflow-y: auto;
    overscroll-behavior: contain;
  }

  /* Sticky rather than a scrolling body wrapper: it pins the close button and
     the unsaved-changes dot with no markup change at all. `top` cancels the
     panel's own padding so the header sits flush against the top edge while
     stuck, and the background is opaque so content cannot show through it. */
  .panel-header {
    position: sticky;
    top: -1rem;
    z-index: var(--z-base);
    margin: calc(-1 * var(--space-4)) calc(-1 * var(--space-4)) 0;
    padding: var(--space-4) var(--space-4) var(--space-2-5);
    background-color: var(--card-background);
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
  }

  .panel-header h2 {
    margin: 0;
    flex: 1;
    font-size: var(--font-size-ui);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .dirty-indicator {
    display: inline-flex;
    align-items: center;
    color: var(--primary-on-surface);
  }

  .close-btn {
    background: none;
    border: none;
    font-size: var(--font-size-icon-sm);
    line-height: 1;
    color: var(--text-secondary);
    cursor: pointer;
    padding: 0 var(--space-1);
    border-radius: var(--radius-sm);
  }

  .close-btn:hover {
    background-color: var(--button-hover);
    color: var(--text-color);
  }

  .control-group {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
  }

  .advanced {
    border-top: 1px solid var(--border-color);
    padding-top: var(--space-3-5);
  }

  .advanced summary {
    cursor: pointer;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
    list-style: revert;
  }

  .advanced summary:hover {
    color: var(--text-color);
  }

  .advanced summary:focus-visible {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 2px;
    border-radius: var(--radius-sm);
  }

  .advanced > .control-group {
    margin-top: var(--space-3-5);
  }

  /* form-elements.css gives every <input> width:100% and a surface fill; the
     number field wants that, but it must not inherit the button transform. */
  .advanced input[type='number'] {
    flex: 1;
    min-width: 0;
    padding: var(--space-1-5) var(--space-2-5);
    font-size: var(--font-size-md);
  }

  .number-row {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .number-row .btn {
    flex: none;
    white-space: nowrap;
  }

  .hint-line {
    display: block;
  }

  .hint-line + .hint-line {
    margin-top: var(--space-1);
  }

  .hint-line.clamped {
    color: var(--warning-text);
  }

  .toggle-row {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2-5);
    cursor: pointer;
  }

  /* form-elements.css sets `input { width: 100% }` with no type exemption, so an
     unreset checkbox stretches to fill the row and shoves its label off to the
     right. Every other panel in the app resets this; the chat surface must too. */
  .toggle-row input[type='checkbox'] {
    flex: none;
    width: 1rem;
    height: 1rem;
    margin: var(--space-0-5) 0 0;
    padding: 0;
    accent-color: var(--primary-color);
    cursor: pointer;
  }

  .toggle-label {
    display: block;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }

  .toggle-hint,
  .range-hint {
    display: block;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    line-height: 1.4;
  }

  .field-label {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }

  .value {
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }

  textarea,
  select {
    width: 100%;
    resize: vertical;
  }

  .char-count {
    align-self: flex-end;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }
</style>
