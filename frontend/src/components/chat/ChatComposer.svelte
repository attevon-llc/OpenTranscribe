<!--
  ChatComposer.svelte — the message input.

  Follows the ChatGPT conventions users already have muscle memory for: Enter
  sends, Shift+Enter adds a newline, the textarea auto-grows to a cap, and the
  circular send button morphs into a square Stop while a reply is streaming
  (rather than sitting disabled, which would strand the user mid-generation).
-->
<script lang="ts">
  import { createEventDispatcher, onMount, tick } from 'svelte';
  import { t } from '$stores/locale';
  import type { StreamStatus } from '$lib/types/chat';

  export let value = '';
  export let status: StreamStatus = 'idle';
  /** No LLM configured — the composer is inert and explains why. */
  export let disabled = false;
  /** Seconds left on a rate-limit wait; sending is held (the draft is kept) until 0. */
  export let blockedFor = 0;
  export let maxLength = 8000;

  const MIN_ROWS = 1;
  const MAX_ROWS = 8;
  const LINE_HEIGHT_PX = 24;

  const dispatch = createEventDispatcher<{ send: string; stop: void }>();

  let textarea: HTMLTextAreaElement;

  $: isStreaming =
    status === 'submitting' ||
    status === 'retrieving' ||
    status === 'thinking' ||
    status === 'streaming';
  $: tooLong = value.length > maxLength;
  $: canSend = value.trim().length > 0 && !tooLong && !disabled && !isStreaming && blockedFor <= 0;
  $: showCounter = value.length > maxLength * 0.9;

  $: placeholder = disabled ? $t('chat.setup.noLlmMessage') : $t('chat.composer.placeholder');

  /**
   * Size the field to its text, or to its placeholder while empty.
   *
   * A placeholder does not count towards `scrollHeight`, so the two-line "chat needs a language
   * model" notice was cut off mid-line in most locales. Measuring it as a value for one
   * synchronous read sizes the field to it without a paint in between.
   */
  async function autoGrow(): Promise<void> {
    await tick();
    // Re-read after the tick: the component may have been destroyed in between.
    if (!textarea) return;
    textarea.style.height = 'auto';
    const showsPlaceholder = textarea.value === '' && textarea.placeholder !== '';
    if (showsPlaceholder) textarea.value = textarea.placeholder;
    const contentHeight = textarea.scrollHeight;
    if (showsPlaceholder) textarea.value = '';
    const maxHeight = MAX_ROWS * LINE_HEIGHT_PX + 16;
    textarea.style.height = `${Math.min(contentHeight, maxHeight)}px`;
    textarea.style.overflowY = contentHeight > maxHeight ? 'auto' : 'hidden';
  }

  function submit(): void {
    if (!canSend) return;
    dispatch('send', value.trim());
    value = '';
    void autoGrow();
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    }
  }

  function handleButton(): void {
    if (isStreaming) {
      dispatch('stop');
    } else {
      submit();
    }
  }

  export function focus(): void {
    textarea?.focus();
  }

  // Re-measure when the field's WIDTH changes (the trace panel opening beside the chat, a window
  // resize): the same text wraps onto a different number of lines. Height changes are ignored,
  // so setting the height here cannot feed back into the observer.
  onMount(() => {
    // On first render the value never changes, so without this the empty field (and its
    // placeholder) was never measured at all.
    void autoGrow();
    if (typeof ResizeObserver === 'undefined') return;
    let width = textarea.clientWidth;
    const observer = new ResizeObserver(() => {
      if (textarea.clientWidth === width) return;
      width = textarea.clientWidth;
      void autoGrow();
    });
    observer.observe(textarea);
    return () => observer.disconnect();
  });

  $: if (value !== undefined && placeholder !== undefined) void autoGrow();
</script>

<div class="composer" class:disabled>
  <div class="input-shell" class:too-long={tooLong}>
    <textarea
      bind:this={textarea}
      bind:value
      on:keydown={handleKeydown}
      rows={MIN_ROWS}
      {placeholder}
      aria-label={$t('chat.composer.placeholder')}
      {disabled}
      data-testid="chat-composer-input"></textarea>

    <button
      type="button"
      class="send-button"
      class:stop={isStreaming}
      on:click={handleButton}
      disabled={!isStreaming && !canSend}
      aria-label={isStreaming ? $t('chat.composer.stop') : $t('chat.composer.send')}
      title={blockedFor > 0
        ? $t('chat.errors.rate_limitedWait', { seconds: blockedFor })
        : isStreaming
          ? $t('chat.composer.stop')
          : $t('chat.composer.send')}
      data-testid={isStreaming ? 'chat-stop' : 'chat-send'}
    >
      {#if isStreaming}
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
          <rect x="5" y="5" width="14" height="14" rx="2" />
        </svg>
      {:else}
        <svg
          width="18"
          height="18"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2.5"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <line x1="12" y1="19" x2="12" y2="5" />
          <polyline points="5 12 12 5 19 12" />
        </svg>
      {/if}
    </button>
  </div>

  <div class="composer-footer">
    {#if tooLong}
      <span class="counter over" data-testid="chat-char-counter">
        {$t('chat.composer.tooLong', { max: maxLength.toLocaleString() })}
      </span>
    {:else if showCounter}
      <span class="counter" data-testid="chat-char-counter">
        {$t('chat.composer.charCount', {
          count: value.length.toLocaleString(),
          max: maxLength.toLocaleString(),
        })}
      </span>
    {/if}
  </div>

  <!--
    Standard AI disclaimer. Deliberately OUTSIDE .composer-footer (a
    space-between row for the character counter) so it stays centred under the
    input at every width, and it is shown on mobile too — the smaller the
    screen, the less other context the reader has.
  -->
  <p class="ai-disclaimer">{$t('chat.composer.disclaimer')}</p>
</div>

<style>
  .composer {
    padding: var(--space-3) 0 0;
  }

  .input-shell {
    display: flex;
    align-items: flex-end;
    gap: var(--space-2);
    padding-block: var(--space-2);
    padding-inline: var(--space-3-5) var(--space-2);
    border: 1px solid var(--field-border);
    border-radius: var(--radius-3xl);
    background-color: var(--field-bg);
    transition:
      border-color var(--duration-fast) ease,
      box-shadow var(--duration-fast) ease;
  }

  .input-shell:focus-within {
    border-color: var(--focus-ring-color);
    box-shadow: var(--field-focus-ring);
  }

  .input-shell.too-long {
    border-color: var(--error-color);
  }

  /* Embedded field: the shell above draws the one rounded box and its focus ring, so every
     property form-elements.css paints on a textarea is reset here (its :focus ring would
     otherwise draw a second outline inside the shell). */
  textarea {
    flex: 1;
    border: none;
    border-radius: 0;
    background: transparent;
    box-shadow: none;
    resize: none;
    outline: none;
    color: var(--text-color);
    font-family: inherit;
    font-size: var(--font-size-ui);
    line-height: 1.5;
    padding: var(--space-1-5) 0;
    max-height: 208px;
    overflow-y: hidden;
  }

  textarea::placeholder {
    color: var(--text-secondary);
  }

  textarea:disabled {
    cursor: not-allowed;
  }

  .send-button {
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 34px;
    height: 34px;
    border: none;
    border-radius: var(--radius-round);
    background-color: var(--primary-color);
    color: var(--text-on-solid);
    cursor: pointer;
    transition:
      background-color var(--duration-fast) ease,
      opacity var(--duration-fast) ease;
  }

  .send-button:disabled {
    background-color: var(--border-color);
    color: var(--text-secondary);
    cursor: not-allowed;
  }

  .send-button:not(:disabled):hover {
    filter: brightness(1.1);
  }

  .send-button.stop {
    background-color: var(--text-color);
    color: var(--background-color);
  }

  /* The icon's own width/height HTML attributes are presentation attributes, not CSS - a
     flex item can compute their used width as 0 before intrinsic SVG sizing resolves.
     Pin size via CSS so the icon is never invisible regardless of browser/layout timing. */
  .send-button svg {
    width: 18px;
    height: 18px;
    flex-shrink: 0;
  }

  .composer-footer {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: var(--space-4);
    padding: var(--space-1-5) var(--space-3) 0;
    min-height: 1.1rem;
  }

  .counter {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }

  .counter.over {
    color: var(--error-text);
    font-weight: var(--font-weight-semibold);
  }

  .ai-disclaimer {
    margin: var(--space-0-5) 0 0;
    text-align: center;
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }
</style>
