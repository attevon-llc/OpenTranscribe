<!--
  ChatMessage.svelte — one turn in the thread.

  User messages render as PLAIN TEXT with `white-space: pre-wrap`, never through
  the markdown pipeline: there is no reason to interpret markup a user typed into
  their own prompt, and not doing so removes a whole class of self-XSS.
  Assistant messages go through ChatMarkdown's sanitized pipeline.
-->
<script lang="ts">
  import { createEventDispatcher, tick } from 'svelte';
  import { t, locale } from '$stores/app/locale';
  import CopyButton from '$components/ui/CopyButton.svelte';
  import ChatMarkdown from './ChatMarkdown.svelte';
  import ChatMessageMeta from './ChatMessageMeta.svelte';
  import ChatReasoning from './ChatReasoning.svelte';
  import ChatSources from './ChatSources.svelte';
  import { formatDateTime, formatLanguageNames } from '$lib/utils/formatting';
  import { chatErrorMessageKey } from '$lib/utils/chatErrors';
  import type { ChatMessage } from '$lib/types/chat';

  export let message: ChatMessage;
  /** True for the newest assistant message (gets the regenerate affordance). */
  export let isLast = false;
  export let streaming = false;
  export let retryBlocked = false;

  const dispatch = createEventDispatcher<{
    regenerate: void;
    retry: void;
    edit: { uuid: string; content: string };
    /** Forwarded from `ChatMessageMeta` — see its own doc comment. */
    disambiguate: string;
  }>();

  let editing = false;
  let draft = '';
  let editArea: HTMLTextAreaElement;
  // Focus must return here when editing ends, or it falls to <body> and a
  // keyboard user loses their place in the thread.
  let editTrigger: HTMLButtonElement;

  async function startEdit(): Promise<void> {
    draft = message.content;
    editing = true;
    await tick();
    editArea?.focus();
    editArea?.select();
  }

  async function endEdit(): Promise<void> {
    editing = false;
    await tick();
    editTrigger?.focus();
  }

  async function submitEdit(): Promise<void> {
    const next = draft.trim();
    await endEdit();
    if (next && next !== message.content) {
      dispatch('edit', { uuid: message.uuid, content: next });
    }
  }

  function handleEditKey(event: KeyboardEvent): void {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      void submitEdit();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      void endEdit();
    }
  }

  /** Local time, shown on hover — absolute beats "2 hours ago" when citing. */
  $: isUser = message.role === 'user';
  $: hasError = message.status === 'error';
  $: wasCancelled = message.status === 'cancelled';
  $: sources = message.citations ?? [];
  // #1213: a recording this answer drew on was destroyed. `withdrawn` has no text to show.
  $: sourceDeleted = !isUser && message.source_state === 'source_deleted';
  $: sourceWithdrawn = !isUser && message.source_state === 'withdrawn';
  // Retrieval found excerpts but none fit the context window, so this answer is
  // not grounded in the user's recordings (issue #384). Shown above the sources
  // block because it changes how the answer should be read.
  $: contextDropped = Boolean(message.msg_metadata?.context_dropped);
  // Nothing reached the model at all — retrieval matched nothing, or failed and
  // degraded to a context-free answer (issue #438). Without this the model's
  // "I don't have enough information" reads as a grounded negative.
  $: noContext = Boolean(message.msg_metadata?.no_context);
  // A specialization of `noContext`: the search backend itself was unavailable
  // rather than genuinely finding nothing (issue #438's open half). Rendered
  // with its own message so "your library has nothing about this" and "search
  // is temporarily unavailable" read as the different problems they are.
  $: retrievalFailed = Boolean(message.msg_metadata?.retrieval_failed);
  // The context included recordings in a language RAG cannot rank or read, so
  // they were effectively invisible to the question (task #37). Transcription is
  // multilingual; retrieval, reranking and prompting are not.
  $: unsupportedLanguage = Boolean(message.msg_metadata?.unsupported_language);
  // Display-only join of an already-downloaded list. Intl.DisplayNames turns the
  // ISO codes the backend sends ("es") into the reader's own language ("Spanish"),
  // falling back to the raw code for anything it does not know.
  $: unsupportedLanguageList = formatLanguageNames(
    message.msg_metadata?.context_languages?.languages ?? [],
    $locale
  );
  $: timestamp = formatDateTime(message.created_at, '', $locale);
  $: canEdit = isUser && !message.pending;
</script>

<article
  class="chat-message"
  class:user={isUser}
  class:assistant={!isUser}
  data-testid={isUser ? 'chat-message-user' : 'chat-message-assistant'}
  data-status={message.status ?? 'complete'}
>
  <div class="bubble">
    {#if isUser}
      {#if editing}
        <div class="edit-box">
          <textarea
            bind:this={editArea}
            bind:value={draft}
            on:keydown={handleEditKey}
            rows="3"
            aria-label={$t('chat.message.edit')}
            data-testid="chat-edit-input"></textarea>
          <div class="edit-actions">
            <button type="button" class="edit-btn primary" on:click={submitEdit}>
              {$t('chat.message.saveAndResend')}
            </button>
            <button type="button" class="edit-btn" on:click={endEdit}>
              {$t('common.cancel')}
            </button>
          </div>
        </div>
      {:else}
        <p class="user-text" dir="auto">{message.content}</p>
      {/if}
    {:else}
      {#if sourceWithdrawn}
        <p class="source-note" data-testid="chat-source-withdrawn">
          {$t('chat.message.sourceWithdrawn')}
        </p>
      {:else}
        {#if message.reasoning_content}
          <ChatReasoning
            content={message.reasoning_content}
            streaming={Boolean(message.reasoningStreaming)}
            startedAt={message.reasoningStartedAt}
            durationMs={message.reasoningDurationMs}
          />
        {/if}

        {#if message.content}
          <ChatMarkdown content={message.content} {streaming} />
        {:else if !hasError}
          <span class="sr-only">{$t('chat.status.thinking')}</span>
        {/if}

        {#if hasError}
          <p class="error-text" data-testid="chat-message-error">
            {$t(chatErrorMessageKey(message.msg_metadata?.error_code))}
          </p>
        {/if}

        {#if wasCancelled}
          <p class="cancelled-note">{$t('chat.message.aborted')}</p>
        {/if}

        {#if contextDropped}
          <p class="context-warning" data-testid="chat-context-dropped">
            {$t('chat.message.contextDropped')}
          </p>
        {:else if retrievalFailed}
          <p class="context-warning" data-testid="chat-retrieval-failed">
            {$t('chat.message.retrievalFailed')}
          </p>
        {:else if noContext}
          <p class="context-warning" data-testid="chat-no-context">
            {$t('chat.message.noContext')}
          </p>
        {/if}

        {#if unsupportedLanguage}
          <p class="context-warning" data-testid="chat-unsupported-language">
            {$t('chat.message.unsupportedLanguage', { languages: unsupportedLanguageList })}
          </p>
        {/if}

        {#if sourceDeleted}
          <p class="source-note" data-testid="chat-source-deleted">
            {$t('chat.message.sourceDeleted')}
          </p>
        {/if}

        <ChatSources {sources} />
        <ChatMessageMeta {message} on:disambiguate={(e) => dispatch('disambiguate', e.detail)} />
      {/if}
    {/if}
  </div>

  {#if !streaming}
    <div class="actions" class:always-visible={hasError}>
      {#if message.content && !sourceWithdrawn}
        <CopyButton
          text={message.content}
          iconOnly
          title={$t('chat.message.copy')}
          label={$t('chat.message.copy')}
          copiedLabel={$t('chat.message.copied')}
        />
      {/if}

      {#if canEdit && !editing}
        <button
          type="button"
          class="action-btn"
          bind:this={editTrigger}
          on:click={startEdit}
          title={$t('chat.message.edit')}
          aria-label={$t('chat.message.edit')}
          data-testid="chat-edit"
        >
          <svg
            width="15"
            height="15"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            aria-hidden="true"
          >
            <path d="M12 20h9" />
            <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
          </svg>
        </button>
      {/if}

      {#if timestamp}
        <span class="timestamp" title={timestamp}>{timestamp}</span>
      {/if}

      {#if !isUser && isLast && !hasError}
        <button
          type="button"
          class="action-btn"
          on:click={() => dispatch('regenerate')}
          disabled={retryBlocked}
          title={$t('chat.message.regenerate')}
          aria-label={$t('chat.message.regenerate')}
          data-testid="chat-regenerate"
        >
          <svg
            width="15"
            height="15"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            aria-hidden="true"
          >
            <polyline points="23 4 23 10 17 10" />
            <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
          </svg>
        </button>
      {/if}

      {#if !isUser && hasError}
        <button
          type="button"
          class="action-btn"
          on:click={() => dispatch('retry')}
          disabled={retryBlocked}
          data-testid="chat-retry"
        >
          {$t('chat.message.retry')}
        </button>
      {/if}
    </div>
  {/if}
</article>

<style>
  .chat-message {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    margin-bottom: var(--space-6);
  }

  .chat-message.user {
    align-items: flex-end;
  }

  .bubble {
    max-width: 100%;
  }

  /* The user's turn is the tinted bubble; the answer is plain flowing text. The tail is the
     logical end-end corner, so it follows the bubble to the left in RTL. */
  .chat-message.user .bubble {
    max-width: min(80%, 42rem);
    padding: var(--space-2-5) var(--space-4);
    border-radius: var(--radius-3xl);
    border-end-end-radius: var(--radius-sm);
    background-color: rgba(var(--primary-color-rgb), 0.1);
  }

  :global([data-theme='dark']) .chat-message.user .bubble {
    background-color: rgba(var(--primary-color-rgb), 0.2);
  }

  .user-text {
    margin: 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    font-size: var(--font-size-body);
    line-height: var(--line-height-body);
    color: var(--text-color);
  }

  .error-text {
    margin: var(--space-1) 0 0;
    padding: var(--space-2-5) var(--space-3);
    border-radius: var(--radius-lg);
    background-color: rgba(var(--error-color-rgb), 0.08);
    border: 1px solid rgba(var(--error-color-rgb), 0.25);
    color: var(--error-text);
    font-size: var(--font-size-md);
  }

  .context-warning {
    margin: var(--space-2) 0 0;
    padding: var(--space-2-5) var(--space-3);
    border-radius: var(--radius-lg);
    /* Theme-provided pair — light/dark parity is handled in theme.css. */
    background-color: var(--warning-bg);
    border: 1px solid var(--warning-border);
    color: var(--text-color);
    font-size: var(--font-size-sm);
    line-height: var(--line-height-snug);
  }

  /* Deleted or withdrawn source (#1213): informational, not an error, so it uses the muted
     text colour and a neutral border that both themes already define. */
  .source-note {
    margin: var(--space-2) 0 0;
    padding: var(--space-2) var(--space-3);
    border: 1px dashed var(--border-color);
    border-radius: var(--radius-lg);
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    line-height: var(--line-height-snug);
  }

  .cancelled-note {
    margin: var(--space-1-5) 0 0;
    font-size: var(--font-size-sm);
    font-style: italic;
    color: var(--text-secondary);
  }

  .actions {
    display: flex;
    align-items: center;
    gap: var(--space-0-5);
    opacity: 0;
    transition: opacity var(--duration-fast) ease;
  }

  .actions:focus-within,
  .chat-message:hover .actions,
  .actions.always-visible {
    opacity: 1;
  }

  .action-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-1);
    min-width: 28px;
    height: 28px;
    padding: 0 var(--space-1-5);
    background: none;
    border: none;
    border-radius: var(--radius-md);
    /* Ghost icon buttons: no global button shadow or hover scale. */
    box-shadow: none;
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    cursor: pointer;
  }

  .action-btn:hover {
    background-color: var(--button-hover);
    color: var(--text-color);
    box-shadow: none;
    transform: none;
  }

  .edit-box {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
    min-width: min(32rem, 70vw);
  }

  .edit-box textarea {
    width: 100%;
    resize: vertical;
  }

  .edit-actions {
    display: flex;
    justify-content: flex-end;
    gap: var(--space-1-5);
  }

  .edit-btn {
    padding: var(--space-1) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background-color: var(--card-background);
    color: var(--text-color);
    font-size: var(--font-size-sm);
    cursor: pointer;
  }

  .edit-btn:hover {
    background-color: var(--button-hover);
  }

  .edit-btn.primary {
    border-color: var(--primary-color);
    color: var(--primary-on-surface);
    font-weight: var(--font-weight-medium);
  }

  .timestamp {
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    padding: 0 var(--space-1);
    font-variant-numeric: tabular-nums;
  }

  @media (prefers-reduced-motion: reduce) {
    .actions {
      transition: none;
    }
  }

  /* Touch devices have no hover — keep actions permanently visible. */
  @media (hover: none) {
    .actions {
      opacity: 1;
    }
  }
</style>
