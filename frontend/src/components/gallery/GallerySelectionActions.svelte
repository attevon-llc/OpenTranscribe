<script lang="ts">
  import { resolve } from '$app/paths';
  import { onMount, onDestroy } from 'svelte';
  import {
    galleryStore,
    galleryState,
    selectedCount,
    allFilesSelected,
  } from '$stores/gallery/gallery';
  import { chatStore } from '$stores/chat/chat';
  import { anchoredPanel } from '$lib/actions/anchoredPanel';
  import { toastStore } from '$stores/app/toast';
  import { user as userStore } from '$stores/auth/auth';
  import { capabilities } from '$stores/app/capabilities';
  import { isCloudEdition } from '$lib/edition';
  import { holdAuthorityForCaller } from '$lib/legalHold/authority';

  // Same expression as SettingsModal.svelte:92 — do not invent a second admin
  // predicate (issue #576).
  $: isAdmin = $userStore?.role === 'admin' || $userStore?.role === 'super_admin';
  // Legal holds: organization admins (managed edition) and instance admins only.
  $: canPlaceHold = holdAuthorityForCaller($capabilities, $userStore, isCloudEdition) !== null;

  /** Mirrors ChatScope.file_uuids max_length in backend/app/schemas/chat.py. */
  const CHAT_MAX_FILES = 100;
  import { goto } from '$app/navigation';
  import { t } from '$stores/app/locale';
  import { demoMode } from '$stores/demo/demo';
  import { supportSessionGate } from '$stores/supportAccess/supportSession';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { HiddenMediaApi, HIDDEN_LIMIT_ERROR } from '$lib/api/hiddenMedia';
  import { getErrorMessage } from '$lib/utils/apiError';
  import type { MediaFile } from '$lib/types/media';

  export let files: MediaFile[] = [];

  /* Derive disabled states reactively from selected file objects.
   *
   * Export and Delete act ON the selection, so with none they were a no-op that
   * looked like a working control — export wrote an empty file, delete did
   * nothing. The Process menu already gated its entries this way, so the
   * toolbar was applying two different rules. Add to collection and Add or
   * Edit Tags are gated the same way for the same reason — with nothing
   * selected they invited the user to add to, or edit, nothing. The toolbar's
   * own Collections and Tags buttons (GalleryPrimaryActions) remain ungated
   * and open the managers. */
  $: selectedFileObjects = files.filter((f) => $galleryState.selectedFiles.has(f.uuid));
  $: hasCompletedSelected = selectedFileObjects.some((f) => f.status === 'completed');
  $: hasFailedSelected = selectedFileObjects.some((f) => f.status === 'error');
  $: hasProcessingSelected = selectedFileObjects.some((f) => f.status === 'processing');
  // `can_delete === false` only: responses that do not compute it leave it unset.
  $: hasDeletableSelected = selectedFileObjects.some((f) => f.can_delete !== false);
  $: hasReprocessable = selectedFileObjects.some(
    (f) => f.status === 'completed' || f.status === 'error' || f.status === 'cancelled'
  );
  // Per-user hide (issue #1102): each entry is offered only when it would change something.
  $: hasShownSelected = selectedFileObjects.some((f) => !f.is_hidden);
  $: hasHiddenSelected = selectedFileObjects.some((f) => f.is_hidden);

  // Dropdown states
  let showProcessMenu = false;
  let showOrganizeMenu = false;
  let processBtn: HTMLButtonElement;
  let organizeBtn: HTMLButtonElement;

  function closeAllMenus() {
    showProcessMenu = false;
    showOrganizeMenu = false;
  }

  function toggleProcessMenu(event: MouseEvent) {
    event.stopPropagation();
    showOrganizeMenu = false;
    showProcessMenu = !showProcessMenu;
  }

  function toggleOrganizeMenu(event: MouseEvent) {
    event.stopPropagation();
    showProcessMenu = false;
    showOrganizeMenu = !showOrganizeMenu;
  }

  function handleClickOutside() {
    if (showProcessMenu || showOrganizeMenu) {
      closeAllMenus();
    }
  }

  onMount(() => {
    document.addEventListener('click', handleClickOutside);
  });

  onDestroy(() => {
    document.removeEventListener('click', handleClickOutside);
  });

  // Event handlers
  function handleSelectFilesClick() {
    galleryStore.setSelecting(true);
  }
  function handleSelectAllFiles() {
    galleryStore.selectAllFiles();
  }
  function handleDeleteSelected() {
    galleryStore.triggerDeleteSelected();
  }
  function handleCancelSelection() {
    galleryStore.clearSelection();
  }
  // Tags sit beside Collections because they are the same kind of thing: metadata
  // over the library, not a place to navigate to. Same destination from inside
  // the Organize menu, which has to close itself.
  function handleTagsFromMenu() {
    galleryStore.triggerTags();
    closeAllMenus();
  }
  function handleAddToCollection() {
    galleryStore.triggerAddToCollection();
    closeAllMenus();
  }
  function handleReprocess() {
    galleryStore.triggerReprocess();
    closeAllMenus();
  }
  function handleSummarize() {
    galleryStore.triggerSummarize();
    closeAllMenus();
  }
  function handleRedact() {
    galleryStore.triggerRedact();
    closeAllMenus();
  }
  function handleRetryFailed() {
    galleryStore.triggerRetryFailed();
    closeAllMenus();
  }
  function handleExport(format: string) {
    galleryStore.triggerExport(format);
    closeAllMenus();
  }
  function handleSpeakerId() {
    galleryStore.triggerSpeakerId();
    closeAllMenus();
  }
  function handleCancelProcessing() {
    galleryStore.triggerCancelProcessing();
    closeAllMenus();
  }
  function handleQuarantine() {
    galleryStore.triggerQuarantine();
    closeAllMenus();
  }
  function handlePlaceHold() {
    galleryStore.triggerPlaceHold();
    closeAllMenus();
  }

  /** Hide the selection from (or show it in) the caller's own views. Nobody else is affected. */
  async function handleSetHidden(hidden: boolean) {
    closeAllMenus();
    const uuids = selectedFileObjects.filter((f) => !!f.is_hidden !== hidden).map((f) => f.uuid);
    if (!uuids.length) return;
    try {
      const results = await HiddenMediaApi.setHiddenMany(uuids, hidden);
      const changed = results.filter((r) => r.success).length;
      if (changed > 0) {
        toastStore.success(
          $t(hidden ? 'gallery.hidden.hiddenCount' : 'gallery.hidden.unhiddenCount', {
            count: changed,
          })
        );
      }
      if (results.some((r) => r.error === HIDDEN_LIMIT_ERROR)) {
        toastStore.error($t('gallery.hidden.limitReached'));
      } else if (changed < results.length) {
        toastStore.error($t('gallery.hidden.someFailed', { count: results.length - changed }));
      }
      galleryStore.notifyHiddenChanged();
    } catch (err) {
      toastStore.error(getErrorMessage(err, $t('gallery.hidden.failed')));
    }
  }

  /**
   * Hand the selection to /chat.
   *
   * Passed through the store rather than the URL: a bulk selection can run to
   * hundreds of uuids, well past what a query string can carry. The gallery
   * selection is left intact, matching how bulk export behaves.
   */
  async function handleChat() {
    const completed = selectedFileObjects
      .filter((f) => f.status === 'completed')
      .map((f) => f.uuid);
    if (!completed.length) return;

    // ChatScope.file_uuids is capped at 100 server-side. Truncating with a
    // notice beats letting the create/estimate calls 422 with no explanation.
    const capped = completed.slice(0, CHAT_MAX_FILES);
    if (completed.length > CHAT_MAX_FILES) {
      toastStore.info(
        $t('gallery.bulk.chatTruncated', { used: CHAT_MAX_FILES, total: completed.length })
      );
    }

    chatStore.setPendingContext(capped);
    closeAllMenus();
    await goto(resolve('/chat/[[conversationId]]', {}));
  }
</script>

<!-- `.gallery-action-buttons` is the single most load-bearing selector in the
     e2e suite (see gallery/CLAUDE.md) — it must render unconditionally, on
     first paint, independent of whether the file list has loaded. It stays on
     THIS wrapper (not GalleryPrimaryActions) because this is the group that is
     always present: a lone "Select items" button in normal mode, expanding in
     place into the full selection toolbar. -->
<div class="gallery-action-buttons">
  {#if $galleryState.isSelecting}
    <!-- Selection mode: consolidated into dropdown groups -->
    <div class="selection-actions">
      <button
        class="btn btn-primary action-btn select-all-btn"
        on:click={handleSelectAllFiles}
        title={$t('gallery.bulk.selectAllTooltip')}
      >
        {$allFilesSelected ? $t('nav.deselectAll') : $t('nav.selectAll')}
      </button>

      <div class="action-separator"></div>

      <!-- Process dropdown. Every entry writes (or feeds an LLM), so a read-only
           support session gets none of it. -->
      {#if !$supportSessionGate.readOnly}
        <div class="dropdown-container">
          <button
            bind:this={processBtn}
            class="btn btn-primary action-btn process-btn"
            on:click={toggleProcessMenu}
            title={$t('gallery.bulk.processTooltip')}
          >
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
              <polyline points="23 4 23 10 17 10"></polyline>
              <polyline points="1 20 1 14 7 14"></polyline>
              <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"></path>
            </svg>
            <span>{$t('gallery.bulk.processCount', { count: $selectedCount })}</span>
            <svg
              class="chevron"
              class:open={showProcessMenu}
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
              <polyline points="6 9 12 15 18 9"></polyline>
            </svg>
          </button>
          {#if showProcessMenu}
            <div
              role="presentation"
              class="dropdown-menu"
              use:anchoredPanel={{ anchor: processBtn, width: 'content' }}
              on:click|stopPropagation
            >
              <button
                class="dropdown-item"
                on:click={handleReprocess}
                disabled={!hasReprocessable}
                title={$t('gallery.bulk.reprocessTooltip')}
              >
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
                  <polyline points="23 4 23 10 17 10"></polyline>
                  <polyline points="1 20 1 14 7 14"></polyline>
                  <path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"
                  ></path>
                </svg>
                {$t('gallery.bulk.reprocess')}
              </button>
              {#if !$supportSessionGate.active}
                <button
                  class="dropdown-item"
                  on:click={handleChat}
                  disabled={!hasCompletedSelected}
                  title={$t('gallery.bulk.chatWithSelectedTooltip')}
                  data-testid="gallery-chat-with-selected"
                >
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
                    <path
                      d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"
                    ></path>
                  </svg>
                  {$t('gallery.bulk.aiChatWithSelected', {
                    count: Math.min(
                      selectedFileObjects.filter((f) => f.status === 'completed').length,
                      CHAT_MAX_FILES
                    ),
                  })}
                </button>
              {/if}
              <button
                class="dropdown-item"
                on:click={handleSummarize}
                disabled={!hasCompletedSelected}
                title={$t('gallery.bulk.summarizeTooltip')}
              >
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
                  <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                  <polyline points="14 2 14 8 20 8"></polyline>
                  <line x1="16" y1="13" x2="8" y2="13"></line>
                  <line x1="16" y1="17" x2="8" y2="17"></line>
                </svg>
                {$t('gallery.bulk.summarize')}
              </button>
              <button
                class="dropdown-item"
                on:click={handleRedact}
                disabled={!hasCompletedSelected}
                title={$t('gallery.bulk.redactTooltip')}
              >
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
                  <path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"></path>
                  <path
                    d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"
                  ></path>
                  <path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"
                  ></path>
                  <line x1="2" y1="2" x2="22" y2="22"></line>
                </svg>
                {$t('gallery.bulk.redact')}
              </button>
              <button
                class="dropdown-item"
                on:click={handleRetryFailed}
                disabled={!hasFailedSelected}
                title={$t('gallery.bulk.retryFailedTooltip')}
              >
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
                  <polyline points="1 4 1 10 7 10"></polyline>
                  <path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"></path>
                </svg>
                {$t('gallery.bulk.retryFailed')}
              </button>
              <div class="dropdown-divider"></div>
              <button
                class="dropdown-item"
                on:click={handleSpeakerId}
                disabled={!hasCompletedSelected}
                title={$t('gallery.bulk.speakerIdTooltip')}
              >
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
                  <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path>
                  <circle cx="12" cy="7" r="4"></circle>
                </svg>
                {$t('gallery.bulk.speakerId')}
              </button>
              <button
                class="dropdown-item"
                on:click={handleCancelProcessing}
                disabled={!hasProcessingSelected}
                title={$t('gallery.bulk.cancelProcessingTooltip')}
              >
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
                  <circle cx="12" cy="12" r="10"></circle>
                  <line x1="15" y1="9" x2="9" y2="15"></line>
                  <line x1="9" y1="9" x2="15" y2="15"></line>
                </svg>
                {$t('gallery.bulk.cancelProcessing')}
              </button>
            </div>
          {/if}
        </div>
      {/if}

      <!-- Organize dropdown -->
      <div class="dropdown-container">
        <button
          bind:this={organizeBtn}
          class="btn btn-secondary action-btn organize-btn"
          on:click={toggleOrganizeMenu}
          title={$t('gallery.bulk.organizeTooltip')}
        >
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
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"
            ></path>
          </svg>
          <span>{$t('gallery.bulk.organizeCount', { count: $selectedCount })}</span>
          <svg
            class="chevron"
            class:open={showOrganizeMenu}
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
            <polyline points="6 9 12 15 18 9"></polyline>
          </svg>
        </button>
        {#if showOrganizeMenu}
          <div
            role="presentation"
            class="dropdown-menu"
            use:anchoredPanel={{ anchor: organizeBtn, width: 'content' }}
            on:click|stopPropagation
          >
            {#if !$supportSessionGate.active}
              <button
                class="dropdown-item"
                on:click={handleAddToCollection}
                disabled={$selectedCount === 0}
                title={$t('gallery.bulk.addToCollectionTooltip')}
              >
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
                  <path
                    d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"
                  ></path>
                  <line x1="12" y1="11" x2="12" y2="17"></line>
                  <line x1="9" y1="14" x2="15" y2="14"></line>
                </svg>
                {$t('gallery.bulk.addToCollection')}
              </button>
              <button
                class="dropdown-item"
                on:click={handleTagsFromMenu}
                disabled={$selectedCount === 0}
                title={$t('gallery.bulk.tagsTooltip')}
              >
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
                  <path
                    d="M20.59 13.41L13.42 20.58a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"
                  ></path>
                  <line x1="7" y1="7" x2="7.01" y2="7" />
                </svg>
                {$t('gallery.bulk.addOrEditTags')}
              </button>
              <div class="dropdown-divider"></div>
              <button
                class="dropdown-item"
                on:click={() => handleExport('srt')}
                disabled={!hasCompletedSelected}
                title={$t('gallery.bulk.exportSrtTooltip')}
              >
                <MenuIcon name="format-srt" />
                {$t('gallery.bulk.exportSrt')}
              </button>
              <button
                class="dropdown-item"
                on:click={() => handleExport('webvtt')}
                disabled={!hasCompletedSelected}
                title={$t('gallery.bulk.exportWebvttTooltip')}
              >
                <MenuIcon name="format-vtt" />
                {$t('gallery.bulk.exportWebvtt')}
              </button>
              <button
                class="dropdown-item"
                on:click={() => handleExport('txt')}
                disabled={!hasCompletedSelected}
                title={$t('gallery.bulk.exportTxtTooltip')}
              >
                <MenuIcon name="format-txt" />
                {$t('gallery.bulk.exportTxt')}
              </button>
              <div class="dropdown-divider"></div>
              <button
                class="dropdown-item"
                on:click={() => handleSetHidden(true)}
                disabled={!hasShownSelected}
                title={$t('gallery.hidden.hideTooltip')}
                data-testid="gallery-hide-selected"
              >
                <MenuIcon name="eye-off" />
                {$t('gallery.hidden.hide')}
              </button>
              <button
                class="dropdown-item"
                on:click={() => handleSetHidden(false)}
                disabled={!hasHiddenSelected}
                title={$t('gallery.hidden.unhideTooltip')}
                data-testid="gallery-unhide-selected"
              >
                <MenuIcon name="eye" />
                {$t('gallery.hidden.show')}
              </button>
            {/if}
            {#if canPlaceHold && !$supportSessionGate.active}
              <div class="dropdown-divider"></div>
              <!-- Any status may be held: a hold freezes what exists and blocks deletion. The
                   dialog refuses more than 500 files with its own message. -->
              <button
                class="dropdown-item place-hold-item"
                on:click={handlePlaceHold}
                disabled={$selectedCount === 0}
                title={$t('holds.action.placeTooltip')}
                data-testid="gallery-place-hold"
              >
                <MenuIcon name="shield" />
                {$t('holds.action.place')}
              </button>
            {/if}
            {#if isAdmin}
              <div class="dropdown-divider"></div>
              <!-- Every status is quarantinable, deliberately (issue #576 §B.5) —
                   taking down a file that is still downloading infringing content
                   is exactly the case that matters, so this is NOT gated on
                   hasCompletedSelected the way the export entries above are. -->
              <button
                class="dropdown-item quarantine-item"
                on:click={handleQuarantine}
                disabled={$selectedCount === 0}
                title={$t('gallery.bulk.quarantineTooltip')}
              >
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
                  <circle cx="12" cy="12" r="10"></circle>
                  <line x1="4.93" y1="4.93" x2="19.07" y2="19.07"></line>
                </svg>
                {$t('gallery.bulk.quarantine', { count: $selectedCount })}
              </button>
            {/if}
          </div>
        {/if}
      </div>

      <div class="action-separator"></div>

      {#if !$supportSessionGate.readOnly}
        <button
          class="btn btn-danger action-btn delete-btn"
          on:click={handleDeleteSelected}
          disabled={$selectedCount === 0 || !hasDeletableSelected}
          title={$selectedCount > 0 && !hasDeletableSelected
            ? $t('gallery.bulk.deleteNotAllowedTooltip')
            : $t('gallery.bulk.deleteTooltip')}
        >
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
            <polyline points="3 6 5 6 21 6"></polyline>
            <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"
            ></path>
            <line x1="10" y1="11" x2="10" y2="17"></line>
            <line x1="14" y1="11" x2="14" y2="17"></line>
          </svg>
          <span>{$t('nav.deleteSelected', { count: $selectedCount })}</span>
        </button>
      {/if}

      <button
        class="btn btn-secondary action-btn cancel-btn"
        on:click={handleCancelSelection}
        title={$t('gallery.bulk.cancelSelectionTooltip')}
        aria-label={$t('gallery.bulk.cancelSelectionTooltip')}
      >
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
          <line x1="18" y1="6" x2="6" y2="18"></line>
          <line x1="6" y1="6" x2="18" y2="18"></line>
        </svg>
      </button>
    </div>
  {:else}
    <button
      class="btn btn-secondary action-btn select-btn"
      on:click={handleSelectFilesClick}
      disabled={$demoMode}
      title={$demoMode ? $t('demo.readOnlyTooltip') : $t('gallery.bulk.selectFilesTooltip')}
    >
      <span>{$t('nav.selectFiles')}</span>
    </button>
  {/if}
</div>

<style>
  .gallery-action-buttons {
    display: flex;
    align-items: center;
    min-width: 0;
  }

  /* Wraps at every width, not only below 1200px: in German or Russian the row is wider than
     the content column even at 1280px (see GalleryHeader's toolbar rows). */
  .selection-actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .action-separator {
    width: 1px;
    height: 24px;
    background-color: var(--border-color);
    margin: 0 var(--space-0-5);
    flex-shrink: 0;
  }

  /* Base button style */
  .action-btn {
    padding: var(--space-1-5) var(--space-3);
    border-radius: var(--radius-xl);
    font-size: var(--font-size-sm);
    gap: var(--space-1-5);
    flex-shrink: 0;
  }

  .action-btn svg {
    width: 14px;
    height: 14px;
    flex-shrink: 0;
  }

  .chevron {
    transition: transform var(--duration-base) ease;
  }

  .chevron.open {
    transform: rotate(180deg);
  }

  .cancel-btn {
    padding: var(--space-1-5) var(--space-2);
    align-self: stretch;
  }

  /* Dropdown */
  .dropdown-container {
    position: relative;
  }

  /* Placed by anchoredPanel: fixed on <body>, flips above, scrolls when short on room. */
  .dropdown-menu {
    overflow-y: auto;
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-lg);
    min-width: 200px;
    padding: var(--space-1) 0;
  }

  .dropdown-item {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    padding: var(--space-2) var(--space-3);
    border: none;
    background: none;
    color: var(--text-color);
    font-size: var(--font-size-sm);
    cursor: pointer;
    text-align: start;
    transition: background-color var(--duration-fast) ease;
    font-family: inherit;
  }

  .dropdown-item:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .dropdown-item:hover:not(:disabled) {
    background-color: var(--hover-color);
  }

  .dropdown-item svg {
    width: 14px;
    height: 14px;
    flex-shrink: 0;
  }

  .dropdown-divider {
    height: 1px;
    background-color: var(--border-color);
    margin: var(--space-1) 0;
  }

  /* Matches .btn-danger's destructive red — this is also a takedown action.
     Uses --error-text rather than the fill red: measured, #dc2626 on this
     rule's own hover tint (rgba(220,38,38,0.1) over white = rgb(251,233,233)) is
     4.12:1, under WCAG AA. See the v0.6.0 text-vs-fill status-colour split. */
  .quarantine-item {
    color: var(--error-text);
  }

  .quarantine-item:hover:not(:disabled) {
    background-color: var(--error-bg);
  }

  /* Tablet: allow action buttons to wrap */
  @media (max-width: 1200px) {
    .selection-actions {
      gap: var(--space-1-5);
    }

    .action-btn {
      padding: var(--space-1-5) var(--space-2-5);
      font-size: var(--font-size-sm);
    }
  }

  /* Mobile responsive */
  @media (max-width: 768px) {
    .gallery-action-buttons {
      overflow: visible;
    }

    .action-btn svg {
      width: 16px;
      height: 16px;
    }

    .cancel-btn {
      padding: var(--space-1-5) var(--space-2);
    }

    .action-separator {
      height: 20px;
    }
  }

  @media (max-width: 480px) {
    .action-btn {
      padding: var(--space-1-5) var(--space-2-5);
      font-size: var(--font-size-xs);
    }

    .action-separator {
      display: none;
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .action-btn,
    .chevron {
      transition: none;
    }

    .action-btn:hover:not(:disabled) {
      transform: none;
    }
  }
</style>
