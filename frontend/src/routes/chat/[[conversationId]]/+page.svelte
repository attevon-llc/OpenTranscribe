<!--
  /chat — the RAG chat page.

  Coordinator only: it owns layout, guards and route↔store synchronisation;
  every piece of behaviour lives in a child component or the chat store.

  Route shape is `[[conversationId]]` so `/chat` (a fresh conversation, no server
  row yet) and `/chat/{uuid}` (an existing thread) are the same page. The server
  row is created lazily on first send, which keeps abandoned "I opened chat and
  changed my mind" visits from littering the history sidebar.
-->
<script lang="ts">
  import { resolve } from '$app/paths';
  import { CHAT_STATE_ERROR_FALLBACK, CHAT_STATE_ERROR_KEYS, keyFor } from '$lib/i18n/keyMaps';
  import { onDestroy, onMount } from 'svelte';
  import { createRetryCountdown } from '$lib/utils/retryAfter';
  import { goto } from '$app/navigation';
  import { t } from '$stores/locale';
  import { capabilities, isCapabilityEnabled } from '$stores/capabilities';
  import { llmStatusStore, isLLMSettingsUnavailable } from '$stores/app/llmStatus';
  import { chatStore, pinnedModel } from '$stores/chat/chat';
  import { estimateContext, getProject, listProjects } from '$lib/api/chatApi';
  import { availableScopeFileCount } from '$lib/chat/scopeAvailability';
  import {
    emptyScope,
    type ChatProject,
    type ChatProjectDetail,
    type ChatScope,
    type ConversationSettings,
  } from '$lib/types/chat';

  import ChatSidebar from '$components/chat/ChatSidebar.svelte';
  import ProjectModal from '$components/chat/ProjectModal.svelte';
  import ChatThread from '$components/chat/ChatThread.svelte';
  import ChatComposer from '$components/chat/ChatComposer.svelte';
  import ChatContextBar from '$components/chat/ChatContextBar.svelte';
  import ChatEmptyState from '$components/chat/ChatEmptyState.svelte';
  import ChatControlsPanel from '$components/chat/ChatControlsPanel.svelte';
  import ChatTracePanel from '$components/chat/ChatTracePanel.svelte';
  import ChatScopeUnavailable from '$components/chat/ChatScopeUnavailable.svelte';
  import FilePickerModal from '$components/chat/FilePickerModal.svelte';
  import TokenUsagePanel from '$components/chat/TokenUsagePanel.svelte';
  import LargeSelectionWarningModal from '$components/chat/LargeSelectionWarningModal.svelte';

  import type { PageData } from './$types';

  export let data: PageData;

  let composer: ChatComposer;
  let composerValue = '';
  let pickerOpen = false;
  let controlsOpen = false;

  // GH #514. Collapsed by default — an inspector, not a distraction — and the
  // choice persists. Same inline try/catch shape as `RetrievalQualityNotice`,
  // and like it this is a UI preference, so `clearUserState` deliberately does
  // not clear it.
  const TRACE_OPEN_KEY = 'opentr:chat:tracePanelOpen';
  let traceOpen = false;
  let traceReady = false;

  function readTraceOpen(): boolean {
    try {
      return localStorage.getItem(TRACE_OPEN_KEY) === 'open';
    } catch {
      return false;
    }
  }

  function persistTraceOpen(value: boolean): void {
    try {
      localStorage.setItem(TRACE_OPEN_KEY, value ? 'open' : 'closed');
    } catch {
      // Private browsing / quota. A lost preference is not worth an error.
    }
  }
  let sidebarOpen = false;
  let lastLoadedId: string | null = null;
  let gearEl: HTMLButtonElement;
  let isNarrow = false;
  let mediaCleanup: (() => void) | undefined;
  let pendingScope: ChatScope | null = null;

  $: chatEnabled = isCapabilityEnabled($capabilities, 'chat.rag');
  $: llmAvailable = $llmStatusStore.available;
  // From the deployment-wide status, not /llm-settings/status: that router is not
  // mounted when llm.user_settings is disabled (issue #1046).
  $: contextWindow = $llmStatusStore.status?.context_window ?? 0;
  $: state = $chatStore;

  // A 429's Retry-After holds sending (the draft is kept) and Retry/Regenerate (#788).
  const rateCountdown = createRetryCountdown();
  const rateRemaining = rateCountdown.remaining;
  // Keyed on the deadline alone so unrelated store updates (every stream chunk)
  // do not restart the timer.
  $: rateLimitedUntil = state.rateLimitedUntil;
  $: rateCountdown.start(
    rateLimitedUntil ? Math.ceil((rateLimitedUntil - Date.now()) / 1000) : null
  );
  $: hasMessages = state.messages.length > 0;

  // The panel always tracks the LATEST assistant turn, matching every other live
  // indicator on this page. Keyed on the message id rather than recomputed from
  // the array on every store update: during a stream that runs once per delta
  // frame, i.e. hundreds of O(n) scans per answer.
  $: latestAssistant = [...state.messages].reverse().find((m) => m.role === 'assistant');
  $: latestTrace = latestAssistant?.trace;
  $: latestTurnId = latestAssistant?.uuid ?? null;
  $: traceFailedEarly = latestAssistant?.status === 'error' && !latestTrace;
  $: settings = state.activeConversation?.settings ?? state.draftSettings;
  $: if (traceReady) persistTraceOpen(traceOpen);

  $: isStreaming = ['submitting', 'retrieving', 'thinking', 'streaming'].includes(
    state.streamStatus
  );

  // Route → store. Opening a different conversation (including via back/forward)
  // loads it; landing on bare /chat resets to a fresh thread.
  //
  // The self-created check is what keeps the FIRST answer of a new chat alive:
  // sending on /chat creates the conversation and navigates to /chat/{uuid},
  // which lands here mid-stream. Reloading at that moment would clear the
  // optimistic messages the stream is writing into — and the assistant row does
  // not exist server-side until the stream finishes, so the reload would show a
  // lone question and every delta would land nowhere.
  function syncConversation(conversationId: string | null | undefined) {
    if (conversationId && conversationId !== lastLoadedId) {
      lastLoadedId = conversationId;
      if (!chatStore.consumeSelfCreated(conversationId)) {
        void chatStore.openConversation(conversationId);
      }
    } else if (!conversationId && lastLoadedId !== null) {
      lastLoadedId = null;
      chatStore.newConversation();
    }
  }
  $: syncConversation(data.conversationId);

  onMount(() => {
    void chatStore.loadConversations(true);
    void loadProjects();
    // Read BEFORE enabling persistence, or mounting writes the default back
    // over whatever the user chose last time.
    traceOpen = readTraceOpen();
    traceReady = true;

    // Mirror the 900px breakpoint the layout uses. Below it the sidebar is an
    // off-screen drawer; above it, a normal column that must stay reachable.
    const narrow = window.matchMedia('(max-width: 900px)');
    isNarrow = narrow.matches;
    const onChange = (event: MediaQueryListEvent) => {
      isNarrow = event.matches;
    };
    narrow.addEventListener('change', onChange);
    mediaCleanup = () => narrow.removeEventListener('change', onChange);

    // A gallery hand-off ("Chat with 12") is consumed exactly once, so a later
    // navigation back to /chat doesn't silently re-apply a stale selection.
    const handoff = chatStore.consumePendingContext();
    const deepLinked = data.fileUuids.length ? data.fileUuids : null;
    const initial = handoff ?? deepLinked;
    if (initial?.length && !data.conversationId) {
      chatStore.setScope({ ...emptyScope(), file_uuids: initial });
      void chatStore.refreshEstimate();
    }

    if (!data.conversationId) {
      lastLoadedId = null;
    }
  });

  onDestroy(() => {
    rateCountdown.stop();
    mediaCleanup?.();
    // Leaving the page must not leave a stream running in the background.
    if (state.streamStatus === 'streaming') chatStore.stopGeneration();
  });

  /**
   * App-level chat shortcuts, matching what ChatGPT users already reach for.
   *
   * Escape only stops an in-flight generation — it must not steal the key from
   * an open modal or an inline rename, so it checks that a stream is running.
   */
  function handleShortcuts(event: KeyboardEvent): void {
    const mod = event.metaKey || event.ctrlKey;

    if (mod && event.shiftKey && event.key.toLowerCase() === 'o') {
      event.preventDefault();
      void handleNewChat();
      return;
    }

    if (event.key === 'Escape' && sidebarOpen) {
      event.preventDefault();
      sidebarOpen = false;
      return;
    }

    if (event.key === 'Escape' && isStreaming) {
      event.preventDefault();
      chatStore.stopGeneration();
      return;
    }

    // Focus the composer from anywhere that isn't already a text field.
    if (mod && event.key === '/') {
      const tag = (event.target as HTMLElement)?.tagName;
      if (tag !== 'INPUT' && tag !== 'TEXTAREA') {
        event.preventDefault();
        composer?.focus();
      }
    }
  }

  async function handleSend(event: CustomEvent<string>): Promise<void> {
    await chatStore.sendMessage(event.detail);
  }

  function handleSuggestion(event: CustomEvent<string>): void {
    composerValue = event.detail;
    composer?.focus();
  }

  async function handleSelectConversation(event: CustomEvent<string>): Promise<void> {
    sidebarOpen = false;
    await goto(resolve('/chat/[[conversationId]]', { conversationId: event.detail }));
  }

  async function handleNewChat(): Promise<void> {
    sidebarOpen = false;
    chatStore.newConversation();
    await goto(resolve('/chat/[[conversationId]]', {}));
  }

  // --- projects (#360) ---
  let projects: ChatProject[] = [];
  let projectModalOpen = false;
  let editingProject: ChatProjectDetail | null = null;

  async function loadProjects(): Promise<void> {
    try {
      projects = (await listProjects()).projects;
    } catch {
      projects = [];
    }
  }

  function openNewProject(): void {
    editingProject = null;
    projectModalOpen = true;
  }

  async function openEditProject(uuid: string): Promise<void> {
    try {
      editingProject = await getProject(uuid);
      projectModalOpen = true;
    } catch {
      editingProject = null;
    }
  }

  /** The banner's "Edit project scope": the dead scope is the project's, not the chat's. */
  async function handleEditActiveProject(): Promise<void> {
    const projectUuid = state.activeConversation?.project_uuid;
    if (projectUuid) await openEditProject(projectUuid);
  }

  /** A saved project may have just given the open chat a scope again: re-read the chat. */
  async function handleProjectSaved(): Promise<void> {
    await loadProjects();
    const active = state.activeConversation;
    if (active?.scope_unavailable) await chatStore.openConversation(active.uuid);
  }

  async function newChatInProject(uuid: string): Promise<void> {
    // The conversation row is created lazily on first send, so the project is
    // held in the store and attached at that point rather than creating an empty row.
    sidebarOpen = false;
    chatStore.newConversation();
    chatStore.setPendingProject(uuid);
    await goto(resolve('/chat/[[conversationId]]', {}));
  }

  async function applyScope(scope: ChatScope): Promise<void> {
    await chatStore.persistScope(scope);
    await chatStore.refreshEstimate();
  }

  async function handleScopeConfirm(event: CustomEvent<ChatScope>): Promise<void> {
    pickerOpen = false;
    const scope = event.detail;

    // An oversized selection does not fail — it quietly thins each recording's
    // contribution, so confirm rather than let the user discover it from a
    // vague answer.
    try {
      const estimate = await estimateContext(scope, pinnedModel(state));
      if (estimate.warning_level === 'over') {
        pendingScope = scope;
        chatStore.setScope(scope);
        return;
      }
    } catch {
      // Estimator unavailable — proceed rather than block on an advisory check.
    }

    await applyScope(scope);
  }

  async function confirmLargeSelection(): Promise<void> {
    const scope = pendingScope;
    pendingScope = null;
    if (scope) await applyScope(scope);
  }

  function cancelLargeSelection(): void {
    pendingScope = null;
    // Restore whatever the conversation was actually scoped to.
    chatStore.setScope(state.activeConversation?.scope ?? emptyScope());
  }

  async function handleModelChange(uuid: string | null): Promise<void> {
    // Buffers when no conversation exists yet, so choosing a model on a fresh
    // /chat is applied when the row is created rather than silently dropped.
    await chatStore.applyModel(uuid);
  }

  async function handleClearScope(): Promise<void> {
    await chatStore.persistScope(emptyScope());
    await chatStore.refreshEstimate();
  }

  async function handleRemoveSpeaker(event: CustomEvent<string>): Promise<void> {
    const name = event.detail;
    const current = state.scope;
    await chatStore.persistScope({
      ...current,
      speakers: (current?.speakers ?? []).filter((s) => s !== name),
    });
  }

  /**
   * The reader picked one of the ambiguous speaker-mention candidates
   * (`ChatMessageMeta`'s `disambiguate` chip, forwarded through `ChatMessage`
   * and `ChatThread`). Add the resolved name to the retrieval scope and
   * re-ask the same question so the answer comes back grounded in that
   * speaker's turns specifically.
   */
  async function handleDisambiguateSpeaker(event: CustomEvent<string>): Promise<void> {
    const name = event.detail;
    const current = state.scope;
    const speakers = current?.speakers ?? [];
    if (speakers.includes(name)) return;
    await chatStore.persistScope({ ...current, speakers: [...speakers, name] });
    await chatStore.refreshEstimate();
    await chatStore.regenerate();
  }

  async function handleControlsChange(event: CustomEvent<Partial<ConversationSettings>>) {
    const patch = event.detail;
    if ('use_context' in patch) {
      await chatStore.setUseContext(Boolean(patch.use_context));
      return;
    }
    await chatStore.applySettings(patch);
  }
</script>

<svelte:window on:keydown={handleShortcuts} />

<svelte:head>
  <title>{$t('chat.title')} · OpenTranscribe</title>
</svelte:head>

{#if !chatEnabled}
  <div class="chat-unavailable">
    <p>{$t('chat.errors.unavailable')}</p>
  </div>
{:else}
  <div class="chat-page" class:sidebar-open={sidebarOpen} class:trace-open={traceOpen}>
    <div class="sidebar-pane" inert={isNarrow && !sidebarOpen ? true : undefined}>
      <ChatSidebar
        conversations={state.conversations}
        activeId={state.activeConversationId}
        loading={state.conversationsLoading}
        hasMore={state.conversationsCursor !== null}
        showArchived={state.showArchived}
        on:select={handleSelectConversation}
        on:newChat={handleNewChat}
        on:search={(e) => chatStore.searchConversations(e.detail)}
        on:rename={(e) => chatStore.renameConversation(e.detail.uuid, e.detail.title)}
        on:delete={(e) => chatStore.deleteConversation(e.detail)}
        on:archive={(e) => chatStore.setArchived(e.detail, !state.showArchived)}
        on:toggleArchived={() => chatStore.toggleArchivedView()}
        on:loadMore={() => chatStore.loadConversations()}
        {projects}
        on:newProject={openNewProject}
        on:editProject={(e) => openEditProject(e.detail)}
        on:newChatInProject={(e) => newChatInProject(e.detail)}
      />
    </div>

    <ProjectModal
      isOpen={projectModalOpen}
      project={editingProject}
      on:saved={handleProjectSaved}
      on:deleted={() => {
        void loadProjects();
        void chatStore.loadConversations();
      }}
      on:close={() => (projectModalOpen = false)}
    />

    {#if sidebarOpen}
      <button
        type="button"
        class="sidebar-scrim"
        aria-label={$t('common.close')}
        on:click={() => (sidebarOpen = false)}
      ></button>
    {/if}

    <!-- `<div>`, not `<main>`: this nests inside AppContent.svelte's `<main id="main-content">`
         landmark, and two nested `main` landmarks is itself an axe finding (issue #785). -->
    <div class="chat-main">
      <header class="chat-header">
        <button
          type="button"
          class="hamburger"
          on:click={() => (sidebarOpen = !sidebarOpen)}
          aria-label={$t('chat.toggleSidebar')}
          aria-expanded={sidebarOpen}
        >
          <svg
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            aria-hidden="true"
          >
            <line x1="3" y1="12" x2="21" y2="12" />
            <line x1="3" y1="6" x2="21" y2="6" />
            <line x1="3" y1="18" x2="21" y2="18" />
          </svg>
        </button>

        <h1 class="chat-title">
          {state.activeConversation?.title || $t('chat.newChat')}
        </h1>

        {#if state.activeConversationId}
          <button
            type="button"
            class="gear"
            on:click={() => chatStore.exportConversation('markdown')}
            aria-label={$t('chat.conversation.export')}
            title={$t('chat.conversation.export')}
            data-testid="chat-export"
          >
            <svg
              width="17"
              height="17"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              aria-hidden="true"
            >
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="7 10 12 15 17 10" />
              <line x1="12" y1="15" x2="12" y2="3" />
            </svg>
          </button>
        {/if}

        <!-- NOT gated on `hasMessages`, unlike the export button beside it.
             The panel's whole claim is that you can watch retrieval happen, and
             gating the toggle on an existing turn meant the FIRST question of a
             conversation could only ever be inspected after its answer had
             finished — the one turn a new user actually watches. Opening it on
             an empty thread shows "ask a question to see how it is answered". -->
        <button
          type="button"
          class="gear trace-toggle"
          on:click={() => (traceOpen = !traceOpen)}
          aria-label={$t('chat.trace.toggleLabel')}
          aria-expanded={traceOpen}
          title={$t('chat.trace.toggleLabel')}
          data-testid="chat-trace-toggle"
        >
          <svg
            width="17"
            height="17"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            aria-hidden="true"
          >
            <circle cx="6" cy="5" r="2" />
            <circle cx="18" cy="12" r="2" />
            <circle cx="6" cy="19" r="2" />
            <path d="M6 7v10" />
            <path d="M6 12h10" />
          </svg>
          {#if isStreaming && latestTrace}
            <span class="trace-live-dot" aria-hidden="true"></span>
          {/if}
        </button>

        <button
          type="button"
          class="gear"
          bind:this={gearEl}
          on:click={() => (controlsOpen = !controlsOpen)}
          aria-label={$t('chat.controls.title')}
          aria-expanded={controlsOpen}
          data-testid="chat-controls-toggle"
        >
          <svg
            width="17"
            height="17"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            aria-hidden="true"
          >
            <circle cx="12" cy="12" r="3" />
            <path
              d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"
            />
          </svg>
        </button>

        <ChatControlsPanel
          isOpen={controlsOpen}
          {settings}
          useContext={state.useContext}
          llmConfigUuid={state.activeConversation?.llm_config_uuid ?? state.draftLlmConfigUuid}
          triggerEl={gearEl}
          on:change={handleControlsChange}
          on:model={(e) => handleModelChange(e.detail)}
          on:close={() => (controlsOpen = false)}
        />

        <!-- Rendered from the header, but `position: fixed` takes it out of the
             grid entirely so opening it cannot reflow the answer column. -->
        <ChatTracePanel
          open={traceOpen}
          trace={latestTrace}
          streaming={isStreaming}
          turnId={latestTurnId}
          failedEarly={traceFailedEarly}
          contextOff={!state.useContext}
          hasTurn={hasMessages}
          on:close={() => (traceOpen = false)}
        />
      </header>

      <div class="chat-body">
        {#if state.activeConversation?.scope_unavailable}
          <ChatScopeUnavailable
            reason={state.activeConversation.scope_unavailable_reason ?? null}
            on:choose={() => (pickerOpen = true)}
            on:searchAll={handleClearScope}
            on:editProject={handleEditActiveProject}
          />
        {/if}

        {#if state.error && state.error !== 'chat_scope_unavailable'}
          <div class="chat-error" role="alert" data-testid="chat-error-banner">
            <span>
              {#if state.error === 'rate_limited' && $rateRemaining > 0}
                {$t('chat.errors.rate_limitedWait', { seconds: $rateRemaining })}
              {:else}
                {$t(keyFor(CHAT_STATE_ERROR_KEYS, state.error, CHAT_STATE_ERROR_FALLBACK))}
              {/if}
            </span>
            {#if state.error === 'conversationNotFound'}
              <button type="button" class="error-action" on:click={handleNewChat}>
                {$t('chat.newChat')}
              </button>
            {/if}
          </div>
        {/if}

        {#if hasMessages}
          <ChatThread
            messages={state.messages}
            status={state.streamStatus}
            streamingMessageId={state.streamingMessageId}
            retryBlocked={$rateRemaining > 0}
            on:regenerate={() => chatStore.regenerate()}
            on:retry={() => chatStore.regenerate()}
            on:edit={(e) => chatStore.editMessage(e.detail.uuid, e.detail.content)}
            on:disambiguate={handleDisambiguateSpeaker}
          />
        {:else}
          <ChatEmptyState
            {llmAvailable}
            llmSettingsUnavailable={$isLLMSettingsUnavailable}
            on:suggestion={handleSuggestion}
          />
        {/if}
      </div>

      <div class="chat-footer">
        <TokenUsagePanel usage={state.tokenUsage} {contextWindow} />
        <ChatContextBar
          scope={state.scope}
          availableFileCount={availableScopeFileCount(state.scope, state.activeConversation)}
          useContext={state.useContext}
          estimate={state.contextEstimate}
          on:openPicker={() => (pickerOpen = true)}
          on:clear={handleClearScope}
          on:removeSpeaker={handleRemoveSpeaker}
        />
        <ChatComposer
          bind:this={composer}
          bind:value={composerValue}
          status={state.streamStatus}
          disabled={!llmAvailable}
          blockedFor={$rateRemaining}
          on:send={handleSend}
          on:stop={() => chatStore.stopGeneration()}
        />
      </div>
    </div>
  </div>

  <FilePickerModal
    isOpen={pickerOpen}
    scope={state.scope}
    llmConfigUuid={pinnedModel(state)}
    on:confirm={handleScopeConfirm}
    on:close={() => (pickerOpen = false)}
  />

  <LargeSelectionWarningModal
    isOpen={pendingScope !== null}
    estimate={state.contextEstimate}
    on:proceed={confirmLargeSelection}
    on:cancel={cancelLargeSelection}
  />
{/if}

<style>
  .chat-page {
    display: grid;
    grid-template-columns: 17rem 1fr;
    /* Full-bleed, like every other chat product: the composer sits ON the
       viewport bottom and the page itself never scrolls — only the thread does.
       The app shell pads .content, so cancel that padding rather than
       subtracting it from the height; otherwise the shell's padding is added
       back below the page and the whole window scrolls by exactly 2x padding. */
    margin: calc(-1 * var(--space-4));
    height: calc(100vh - var(--navbar-height));
    overflow: hidden;
  }

  /* Mirrors .content's own breakpoint in +layout.svelte. The negative margin
     must equal the shell's padding exactly: any mismatch reappears as page
     scroll of 2x the difference. */
  @media (min-width: 768px) {
    .chat-page {
      margin: calc(-1 * var(--space-8));
    }
  }

  .sidebar-pane {
    min-height: 0;
    overflow: hidden;
  }

  .chat-main {
    position: relative;
    display: flex;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
    --chat-gutter: 1.25rem;
    padding: 0 var(--chat-gutter);
    transition: padding-inline-end var(--duration-base) cubic-bezier(0.16, 1, 0.3, 1);
  }

  /* ⚠️ The open trace panel MUST reserve its own width, and the earlier
     "it never reflows the answer" rule was wrong about the cost of not doing
     so. The panel is `position: fixed; inset-inline-end: 0; width: var(--chat-trace-panel-width)`, and
     the message column is centred at 52rem inside `1fr` — so measured at a
     1280px viewport the panel's left edge lands at x=896 while the send button
     ends at x=1183. The panel covered the composer by 287px (207px at 1440px),
     and Playwright refused to click Send with
     "<div class="trace-body"> ... intercepts pointer events". Opening the
     inspector made the chat unusable on any laptop-class screen.

     Reserving the width shifts the answer column left, which is exactly what
     Chrome DevTools docked right, VS Code's panels and Linear's detail pane all
     do. A transition keeps it from being a jump. Below the mobile breakpoint
     the panel is a full-width overlay and `.chat-main` is `inert`, so no
     reservation applies — there is nothing behind it to click. */
  @media (min-width: 900px) {
    .chat-page.trace-open .chat-main {
      padding-inline-end: calc(var(--chat-trace-panel-width) + var(--chat-gutter));
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .chat-main {
      transition: none;
    }
  }

  .chat-header {
    position: relative;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3) 0;
    border-bottom: 1px solid var(--border-color);
  }

  .chat-title {
    flex: 1;
    margin: 0;
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .hamburger,
  .gear {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 32px;
    height: 32px;
    border: none;
    border-radius: var(--radius-md);
    /* form-elements.css's bare `button` rule sets a drop-shadow that survives
       unless cleared here — without this, light mode shows an empty shadowed
       box instead of a plain icon button (the shadow all but disappears
       against the dark-mode background, which is why it only showed there). */
    box-shadow: none;
    background: none;
    color: var(--text-secondary);
    cursor: pointer;
  }

  .hamburger {
    display: none;
  }

  .hamburger:hover,
  .gear:hover {
    background-color: var(--button-hover);
    color: var(--text-color);
  }

  /* The icon's width/height HTML attributes are presentation attributes, not
     CSS - a flex item can compute their used width as 0 before intrinsic SVG
     sizing resolves. Pin size via CSS so the icon is never invisible
     regardless of browser/layout timing (same fix as ChatComposer's send icon). */
  .hamburger svg {
    width: 18px;
    height: 18px;
    flex-shrink: 0;
  }

  .gear svg {
    width: 17px;
    height: 17px;
    flex-shrink: 0;
  }

  .chat-body {
    flex: 1;
    display: flex;
    flex-direction: column;
    min-height: 0;
    /* Bleed into the gutters so the thread's scrollbar sits at the pane edge;
       ChatThread re-centres its content at 52rem with inline padding. */
    margin-inline: calc(-1 * var(--chat-gutter));
  }

  .chat-footer {
    max-width: 52rem;
    width: 100%;
    margin: 0 auto;
    padding-bottom: max(var(--space-3), env(safe-area-inset-bottom));
  }

  .chat-error {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    box-sizing: border-box;
    width: calc(100% - 2 * var(--chat-gutter));
    max-width: 52rem;
    margin: var(--space-3) auto 0;
    padding: var(--space-2-5) var(--space-3-5);
    border: 1px solid rgba(var(--error-color-rgb), 0.35);
    border-radius: var(--radius-lg);
    background-color: rgba(var(--error-color-rgb), 0.08);
    color: var(--error-text);
    font-size: var(--font-size-md);
  }

  .error-action {
    margin-inline-start: auto;
    padding: var(--space-1) var(--space-2-5);
    border: 1px solid currentcolor;
    border-radius: var(--radius-md);
    background: none;
    color: inherit;
    font-size: var(--font-size-sm);
    cursor: pointer;
  }

  .error-action:hover {
    background-color: rgba(var(--error-color-rgb), 0.12);
  }

  .chat-unavailable {
    display: flex;
    align-items: center;
    justify-content: center;
    height: 60vh;
    color: var(--text-secondary);
  }

  /* Scoped to this button rather than added to `.gear`: `ChatControlsPanel`
     positions itself against the HEADER, and making every gear a containing
     block would move it. */
  .trace-toggle {
    position: relative;
  }

  .trace-live-dot {
    position: absolute;
    top: 0.28rem;
    inset-inline-end: 0.28rem;
    width: 6px;
    height: 6px;
    border-radius: var(--radius-round);
    background-color: var(--primary-color);
  }

  .sidebar-scrim {
    display: none;
  }

  @media (max-width: 900px) {
    .chat-page {
      grid-template-columns: 1fr;
    }

    .hamburger {
      display: inline-flex;
    }

    .sidebar-pane {
      position: fixed;
      top: var(--content-top);
      bottom: 0;
      inset-inline-start: 0;
      width: min(17rem, 82vw);
      z-index: calc(var(--z-sticky) + 20);
      transform: translateX(-100%);
      transition: transform var(--duration-base) ease;
    }

    :global([dir='rtl']) .sidebar-pane {
      transform: translateX(100%);
    }

    .chat-page.sidebar-open .sidebar-pane,
    :global([dir='rtl']) .chat-page.sidebar-open .sidebar-pane {
      transform: translateX(0);
    }

    .sidebar-scrim {
      display: block;
      position: fixed;
      inset: var(--navbar-height) 0 0 0;
      z-index: calc(var(--z-sticky) + 19);
      border: none;
      background-color: var(--modal-backdrop);
      cursor: pointer;
    }

    .chat-main {
      --chat-gutter: 0.85rem;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .sidebar-pane {
      transition: none;
    }
  }
</style>
