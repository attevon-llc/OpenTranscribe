<script lang="ts">
  import { resolve } from '$app/paths';
  import { formatDuration } from '$lib/utils/formatting';
  import { goto } from '$app/navigation';
  import { pageStore } from '$stores/app/pageStore';
  import { user, logout } from '$stores/auth/auth';
  import { onMount, onDestroy, tick } from 'svelte';
  import ThemeToggle from './ThemeToggle.svelte';
  import NavbarBrand from '$components/navbar/NavbarBrand.svelte';
  import UserDropdown from '$components/navbar/UserDropdown.svelte';
  import UsageBadge from '$lib/cloud/components/UsageBadge.svelte';
  import UpgradeButton from '$lib/cloud/components/UpgradeButton.svelte';
  import { isCloudEdition } from '$lib/edition';

  // Import the centralized notification panel store
  import {
    showNotificationsPanel,
    toggleNotificationsPanel,
  } from '$stores/notifications/notificationsPanel';
  import { unreadCount } from '$stores/websocket/websocket';

  // Import recording store
  import { recordingStore, recordingManager } from '$stores/live/recording';

  // Import upload store for background uploads
  import { uploadsStore } from '$stores/upload/uploads';
  import { supportSessionGate } from '$stores/supportAccess/supportSession';
  import { toastStore } from '$stores/app/toast';

  // Import settings modal store
  import { settingsModalStore } from '$stores/settings/settingsModalStore';

  // Import i18n
  import { t } from '$stores/app/locale';
  import { liveAvailable, loadLiveAvailability } from '$stores/live/liveAvailability';
  import { prefetchSpeakersData } from '$lib/gallery/prefetch';

  // Capability gating (chat surface)
  import { capabilities, isCapabilityEnabled } from '$stores/app/capabilities';

  // Recording control popup state
  let showRecordingControls = false;

  // About modal state
  let showAboutModal = false;
  // Fetched on first open (keeps ~700 lines out of the root-layout bundle budget). A failed fetch
  // (stale chunk hash after a release, flaky network) must not leave the logo a silent no-op:
  // we reset and tell the user, and the next click retries.
  let AboutModal: typeof import('./AboutModal.svelte').default | null = null;
  async function openAbout() {
    if (!AboutModal) {
      try {
        const m = await import('./AboutModal.svelte');
        AboutModal = m.default;
      } catch {
        toastStore.error($t('nav.aboutLoadFailed'));
        return;
      }
    }
    showAboutModal = true;
  }

  // Mobile menu state
  let mobileMenuOpen = false;

  // Close mobile menu on route change
  $: if ($pageStore.url.pathname) mobileMenuOpen = false;

  // Drawer focus (WCAG 2.4.3): focus enters the drawer on open, Tab is trapped inside
  // the drawer plus its toggle while open, and focus returns to the toggle on close.
  let navLinksEl: HTMLElement | undefined;
  let toggleEl: HTMLButtonElement | undefined;
  let drawerWasOpen = false;
  const FOCUSABLE = 'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])';

  function drawerFocusables(): HTMLElement[] {
    const inside = navLinksEl
      ? Array.from(navLinksEl.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
          (el) => el.offsetParent !== null
        )
      : [];
    return toggleEl ? [...inside, toggleEl] : inside;
  }

  async function moveDrawerFocus(open: boolean): Promise<void> {
    await tick();
    if (open) drawerFocusables()[0]?.focus();
    else toggleEl?.focus();
  }

  function syncDrawerFocus(open: boolean) {
    if (open === drawerWasOpen) return;
    drawerWasOpen = open;
    // tick() rejects only when flushing some other pending update throws. Nothing here can
    // recover from that, but it is logged rather than left as an unhandled rejection.
    moveDrawerFocus(open).catch((error: unknown) => console.error('Drawer focus failed:', error));
  }
  $: syncDrawerFocus(mobileMenuOpen);

  function handleDrawerKeydown(event: KeyboardEvent) {
    if (!mobileMenuOpen) return;
    if (event.key === 'Escape') {
      mobileMenuOpen = false;
      return;
    }
    if (event.key !== 'Tab') return;
    const items = drawerFocusables();
    const first = items[0];
    const last = items.at(-1);
    if (first === undefined || last === undefined) return;
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  // Reactive recording state from store - use store directly
  $: hasActiveRecording = $recordingStore.hasActiveRecording;
  $: isRecording = $recordingStore.isRecording;
  $: recordingDuration = $recordingStore.recordingDuration;
  $: isPaused = $recordingStore.isPaused;
  $: recordedBlob = $recordingStore.recordedBlob;

  // Reactive statements for active page detection
  $: currentPath = $pageStore.url.pathname;
  $: isGalleryActive = currentPath === '/' || (currentPath as string) === '';
  $: isSpeakersActive = currentPath === '/speakers' || currentPath.startsWith('/speakers/');
  $: isLiveActive = currentPath === '/live' || currentPath.startsWith('/live/');
  $: isChatActive = currentPath.startsWith('/chat');
  $: isSearchActive = currentPath.startsWith('/search');
  // Fail-open like every capability gate: hiding the link is cosmetic, the
  // backend 404s the whole chat router when the capability is off. The link
  // stays visible when the LLM is merely unconfigured — /chat shows the setup CTA.
  $: chatEnabled = isCapabilityEnabled($capabilities, 'chat.rag');

  // User dropdown component reference (state lives in the child)
  let userDropdown: UserDropdown;

  // Notification panel state
  let showNotifs = false;
  const unsubscribe = showNotificationsPanel.subscribe((value) => {
    showNotifs = value;
  });

  /**
   * Handle user logout
   */
  function handleLogout() {
    void logout();
    void goto(resolve('/login'));
  }

  /**
   * Close the notifications panel when the user dropdown opens.
   */
  function handleUserDropdownOpen() {
    if (showNotifs) {
      showNotificationsPanel.set(false);
    }
  }

  /**
   * Open settings from the user dropdown.
   */
  function handleOpenSettings() {
    mobileMenuOpen = false;
    settingsModalStore.open('system-statistics');
  }

  /**
   * Close the mobile menu when a user-dropdown item is selected.
   */
  function handleUserMenuItemSelected() {
    mobileMenuOpen = false;
  }

  /**
   * Toggle the notifications panel
   * @param {MouseEvent} event - The mouse click event
   */
  function handleToggleNotifications(event: MouseEvent) {
    event.stopPropagation(); // Prevent event from bubbling up
    // On a phone the bell sits inside the open menu, which stacks above the panel: leave
    // it open and the panel opens hidden behind it.
    mobileMenuOpen = false;
    toggleNotificationsPanel();
    // Close user dropdown when opening notifications
    if (!showNotifs) {
      userDropdown?.close();
    }
  }

  /**
   * Toggle recording controls popup
   */
  function toggleRecordingControls(event: MouseEvent) {
    event.stopPropagation();
    showRecordingControls = !showRecordingControls;
    // Close notifications panel when opening recording controls
    if (showRecordingControls && showNotifs) {
      showNotificationsPanel.set(false);
    }
  }

  /**
   * Stop recording
   */
  function handleStopRecording(event: MouseEvent) {
    event.stopPropagation();
    recordingManager.stopRecording();
    // Explicitly keep popup open to show upload/delete options
    showRecordingControls = true;
  }

  /**
   * Pause/resume recording
   */
  function handleTogglePause(event: MouseEvent) {
    event.stopPropagation();
    if (isPaused) {
      recordingManager.resumeRecording();
    } else {
      recordingManager.pauseRecording();
    }
  }

  /**
   * Navigate to recording modal (fallback option)
   */
  function handleOpenRecordingModal(event: MouseEvent) {
    event.stopPropagation();
    void goto(resolve('/'));
    setTimeout(() => {
      window.dispatchEvent(
        new CustomEvent('openAddMediaModal', {
          detail: { activeTab: 'record' },
        })
      );
    }, 100);
    showRecordingControls = false;
  }

  /**
   * Upload recorded audio directly from popup using background upload service
   */
  function handleUploadRecording(event: MouseEvent) {
    event.stopPropagation();
    if (recordedBlob) {
      // Generate filename
      const filename = `recording_${new Date().toISOString().replace(/[:.]/g, '-')}.webm`;

      // Add to upload queue using background service
      uploadsStore.addRecording(recordedBlob, filename);

      // Show success toast
      toastStore.success($t('nav.uploadStarted', { filename }));

      // Clear recording after queuing upload
      recordingManager.clearRecording();
      showRecordingControls = false; // Close popup after upload
    }
  }

  /**
   * Delete recorded audio
   */
  function handleDeleteRecording(event: MouseEvent) {
    event.stopPropagation();
    recordingManager.clearRecording();
    showRecordingControls = false; // Close popup after delete
  }

  /**
   * Format recording duration for display with consistent width
   */
  // Make recording status reactive
  $: recordingStatusClass = (() => {
    if (isRecording && !isPaused) {
      return 'recording-live'; // Red - Recording in progress with pulse
    } else {
      return 'recording-standby'; // Green - Paused, stopped, or ready
    }
  })();

  /**
   * Get recording status title text
   */
  function getRecordingStatusTitle() {
    if (isRecording && !isPaused) {
      return $t('nav.recordingLive');
    } else if (isRecording && isPaused) {
      return $t('nav.recordingPaused');
    } else if (recordedBlob) {
      return $t('nav.recordingComplete');
    } else {
      return $t('nav.recordingStandby');
    }
  }

  // Recording controls ref for click outside detection
  let recordingControlsRef: HTMLElement | null = null;

  /**
   * Handle clicks outside the recording controls to close them
   * @param {MouseEvent} event - The mouse event
   */
  function handleClickOutside(event: MouseEvent) {
    // Close recording controls when clicking outside (but not inside the popup)
    if (
      showRecordingControls &&
      recordingControlsRef &&
      event.target &&
      !recordingControlsRef.contains(event.target as Node)
    ) {
      showRecordingControls = false;
    }
  }

  function closeMobileMenu() {
    mobileMenuOpen = false;
  }

  // Setup and cleanup event listeners
  onMount(() => {
    document.addEventListener('click', handleClickOutside);
    void loadLiveAvailability();

    // Cloud edition: prime the usage/billing stores so the navbar badge +
    // upgrade CTA render. Best-effort — failures leave the badge hidden.
    if (isCloudEdition) {
      // Dynamic, so the community build (isCloudEdition folded to false) drops the seam module.
      void import('$lib/cloud')
        .then((cloud) => Promise.all([cloud.refreshUsage(), cloud.refreshBilling()]))
        .catch(() => {});
    }
  });

  onDestroy(() => {
    document.removeEventListener('click', handleClickOutside);
    unsubscribe();
  });
</script>

<svelte:window on:keydown={handleDrawerKeydown} />

<nav class="navbar">
  <div class="navbar-container">
    <!-- Far Left: OpenTranscribe Logo -->
    <NavbarBrand on:about={openAbout} />

    <!-- Spacer to push right elements to far right -->
    <div class="navbar-spacer"></div>

    <div class="nav-links" class:open={mobileMenuOpen} bind:this={navLinksEl}>
      <!-- Gallery. Always present, like every other destination: a nav whose
           items appear and disappear shifts the other items under the cursor
           and gives no stable place to aim for. -->
      <a
        href={resolve('/')}
        title={$t('nav.gallery')}
        class="nav-link"
        class:active={isGalleryActive}
        aria-current={isGalleryActive ? 'page' : undefined}
        data-testid="nav-gallery"
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="18"
          height="18"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect>
          <circle cx="8.5" cy="8.5" r="1.5"></circle>
          <polyline points="21 15 16 10 5 21"></polyline>
        </svg>
        <span class="nav-label">{$t('nav.gallery')}</span>
      </a>

      <!-- Search and chat are refused under a support grant, so the entries are hidden. -->
      {#if !$supportSessionGate.active}
        <!-- Search link -->
        <a
          href={resolve('/search')}
          title={$t('nav.transcriptSearch')}
          class="nav-link"
          class:active={isSearchActive}
          aria-current={isSearchActive ? 'page' : undefined}
          data-testid="nav-search"
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <circle cx="11" cy="11" r="8"></circle>
            <line x1="21" y1="21" x2="16.65" y2="16.65"></line>
          </svg>
          <span class="nav-label">{$t('nav.transcriptSearch')}</span>
        </a>
      {/if}

      <!-- Chat link -->
      {#if chatEnabled && !$supportSessionGate.active}
        <a
          href={resolve('/chat/[[conversationId]]', {})}
          title={$t('nav.aiChat')}
          class="nav-link"
          class:active={isChatActive}
          aria-current={isChatActive ? 'page' : undefined}
          data-testid="nav-chat"
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="18"
            height="18"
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
          <span class="nav-label">{$t('nav.aiChat')}</span>
        </a>
      {/if}

      <!-- Speaker management creates profiles (refused under a support grant) and lists the whole tenant, so it is hidden. -->
      {#if !$supportSessionGate.active}
        <!-- Speakers link -->
        <a
          href={resolve('/speakers')}
          title={$t('nav.speakers')}
          class="nav-link"
          class:active={isSpeakersActive}
          aria-current={isSpeakersActive ? 'page' : undefined}
          data-testid="nav-speakers"
          on:mouseenter={prefetchSpeakersData}
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="18"
            height="18"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"></path>
            <circle cx="9" cy="7" r="4"></circle>
            <path d="M23 21v-2a4 4 0 0 0-3-3.87"></path>
            <path d="M16 3.13a4 4 0 0 1 0 7.75"></path>
          </svg>
          <span class="nav-label">{$t('nav.speakers')}</span>
        </a>

        <!-- Live transcription starts a session (refused under a support grant) and needs an installed engine. -->
        {#if $liveAvailable}
          <a
            href={resolve('/live')}
            title={$t('live.nav.label')}
            class="nav-link"
            class:active={isLiveActive}
            aria-current={isLiveActive ? 'page' : undefined}
            data-testid="nav-live"
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path d="M12 1a4 4 0 0 0-4 4v7a4 4 0 0 0 8 0V5a4 4 0 0 0-4-4z"></path>
              <path d="M19 10v2a7 7 0 0 1-14 0v-2"></path>
              <line x1="12" y1="19" x2="12" y2="23"></line>
            </svg>
            <span class="nav-label">{$t('live.nav.label')}</span>
          </a>
        {/if}
      {/if}

      <!-- Notifications button -->
      <button
        class="notifications-btn"
        on:click={handleToggleNotifications}
        aria-label={$unreadCount > 0
          ? $t('nav.notificationsWithUnread', { count: $unreadCount })
          : $t('nav.notificationsTooltip')}
        title={$unreadCount > 0
          ? $t('nav.notificationsWithUnread', { count: $unreadCount })
          : $t('nav.notificationsTooltip')}
      >
        <svg
          xmlns="http://www.w3.org/2000/svg"
          width="20"
          height="20"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"></path>
          <path d="M13.73 21a2 2 0 0 1-3.46 0"></path>
        </svg>
        {#if $unreadCount > 0}
          <span class="notification-badge">{$unreadCount}</span>
        {/if}
      </button>

      <!-- Cloud edition: usage badge + upgrade CTA (each self-gates / hides
           when not applicable). Sits between notifications and the user menu. -->
      {#if isCloudEdition}
        <UsageBadge />
        <UpgradeButton />
      {/if}

      <!-- Recording indicator (when active) -->
      {#if hasActiveRecording}
        <div class="recording-container">
          <button
            class="recording-indicator {recordingStatusClass}"
            on:click={toggleRecordingControls}
            title={$t('nav.recordingTooltip', {
              status: getRecordingStatusTitle(),
              duration: formatDuration(recordingDuration, { padHours: true }),
            })}
          >
            <div class="recording-pulse {recordingStatusClass}"></div>
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              class="mic-icon"
            >
              <path d="M12 1a4 4 0 0 0-4 4v7a4 4 0 0 0 8 0V5a4 4 0 0 0-4-4z"></path>
              <path d="M19 10v2a7 7 0 0 1-14 0v-2"></path>
              <line x1="12" y1="19" x2="12" y2="23"></line>
              <line x1="8" y1="23" x2="16" y2="23"></line>
            </svg>
            <span class="recording-time">
              {formatDuration(recordingDuration, { padHours: true })}
            </span>
          </button>

          {#if showRecordingControls}
            <div class="recording-controls-popup" bind:this={recordingControlsRef}>
              <div class="popup-header">
                <div class="recording-status">
                  {#if isRecording}
                    <div class="status-dot {isPaused ? 'paused' : 'recording'}"></div>
                    <span>{isPaused ? $t('nav.paused') : $t('nav.recording')}</span>
                    <span class="duration">
                      {formatDuration(recordingDuration, { padHours: true })}
                    </span>
                  {:else if recordedBlob}
                    <div class="status-dot completed"></div>
                    <span>{$t('nav.recordingCompleteStatus')}</span>
                    <span class="duration">
                      {formatDuration(recordingDuration, { padHours: true })}
                    </span>
                  {:else}
                    <div class="status-dot idle"></div>
                    <span>{$t('nav.readyToRecord')}</span>
                  {/if}
                </div>
              </div>

              <div class="popup-controls">
                {#if isRecording}
                  <!-- Recording controls -->
                  <button
                    class="control-btn pause-btn"
                    on:click={handleTogglePause}
                    aria-label={isPaused ? $t('nav.resumeRecording') : $t('nav.pauseRecording')}
                    title={isPaused ? $t('nav.resumeRecording') : $t('nav.pauseRecording')}
                  >
                    {#if isPaused}
                      <svg
                        width="16"
                        height="16"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        stroke-width="2"
                      >
                        <polygon points="5 3 19 12 5 21 5 3"></polygon>
                      </svg>
                    {:else}
                      <svg
                        width="16"
                        height="16"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        stroke-width="2"
                      >
                        <rect x="6" y="4" width="4" height="16"></rect>
                        <rect x="14" y="4" width="4" height="16"></rect>
                      </svg>
                    {/if}
                  </button>

                  <button
                    class="control-btn stop-btn"
                    on:click={handleStopRecording}
                    aria-label={$t('nav.stopRecording')}
                    title={$t('nav.stopRecording')}
                  >
                    <svg
                      width="16"
                      height="16"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="2"
                    >
                      <rect x="3" y="3" width="18" height="18"></rect>
                    </svg>
                  </button>
                {:else if recordedBlob}
                  <!-- Completed recording controls - reordered to prevent accidental deletion -->
                  <button
                    class="control-btn delete-btn"
                    on:click={handleDeleteRecording}
                    aria-label={$t('nav.deleteRecording')}
                    title={$t('nav.deleteRecording')}
                  >
                    <svg
                      width="16"
                      height="16"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="2"
                    >
                      <polyline points="3 6 5 6 21 6"></polyline>
                      <path
                        d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"
                      ></path>
                      <line x1="10" y1="11" x2="10" y2="17"></line>
                      <line x1="14" y1="11" x2="14" y2="17"></line>
                    </svg>
                  </button>

                  <button
                    class="control-btn upload-btn"
                    on:click={handleUploadRecording}
                    aria-label={$t('nav.uploadRecording')}
                    title={$t('nav.uploadRecording')}
                  >
                    <svg
                      width="16"
                      height="16"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="2"
                    >
                      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                      <polyline points="17 8 12 3 7 8"></polyline>
                      <line x1="12" y1="3" x2="12" y2="15"></line>
                    </svg>
                  </button>
                {/if}

                <!-- Always show expand button -->
                <button
                  class="control-btn modal-btn"
                  on:click={handleOpenRecordingModal}
                  aria-label={$t('nav.openFullRecording')}
                  title={$t('nav.openFullRecording')}
                >
                  <svg
                    width="16"
                    height="16"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="2"
                  >
                    <polyline points="15 3 21 3 21 9"></polyline>
                    <polyline points="9 21 3 21 3 15"></polyline>
                    <line x1="21" y1="3" x2="14" y2="10"></line>
                    <line x1="3" y1="21" x2="10" y2="14"></line>
                  </svg>
                </button>
              </div>
            </div>
          {/if}
        </div>
      {/if}

      <!-- Theme toggle switch -->
      <div class="theme-toggle-container">
        <ThemeToggle />
      </div>

      <!-- User profile dropdown -->
      <UserDropdown
        bind:this={userDropdown}
        user={$user}
        on:open={handleUserDropdownOpen}
        on:openSettings={handleOpenSettings}
        on:itemSelected={handleUserMenuItemSelected}
        on:logout={handleLogout}
      />
    </div>

    <div class="mobile-toggle">
      <button
        bind:this={toggleEl}
        on:click|stopPropagation={() => (mobileMenuOpen = !mobileMenuOpen)}
        aria-label={$t('nav.menu')}
        aria-expanded={mobileMenuOpen}
      >
        <span class="sr-only">{$t('nav.menu')}</span>
        {#if mobileMenuOpen}
          <!-- X icon when open -->
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="24"
            height="24"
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
        {:else}
          <!-- Hamburger icon when closed -->
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="24"
            height="24"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
          >
            <line x1="3" y1="12" x2="21" y2="12"></line>
            <line x1="3" y1="6" x2="21" y2="6"></line>
            <line x1="3" y1="18" x2="21" y2="18"></line>
          </svg>
        {/if}
      </button>
    </div>
  </div>
</nav>

{#if mobileMenuOpen}
  <div role="presentation" class="mobile-overlay" on:click={closeMobileMenu}></div>
{/if}

<!-- The notifications panel is mounted once, by routes/+layout.svelte. A second mount here
     rendered a duplicate panel (and a second scroll lock) while the panel was open. -->

<!-- About Modal -->
{#if AboutModal}
  <svelte:component this={AboutModal} bind:showModal={showAboutModal} />
{/if}

<style>
  .navbar {
    position: fixed;
    top: 0;
    inset-inline: 0;
    height: calc(60px + env(safe-area-inset-top, 0px));
    padding-top: env(safe-area-inset-top, 0);
    background-color: var(--navbar-bg);
    border-bottom: 1px solid var(--navbar-border);
    box-shadow: var(--navbar-shadow);
    z-index: var(--z-navbar);
    overflow: visible; /* Allow button hover effects to display properly */
  }

  .navbar-container {
    display: flex;
    align-items: center;
    height: 100%;
    padding: var(--space-3) var(--space-6); /* Increased vertical padding to prevent button clipping on hover */
    max-width: 1600px;
    margin: 0 auto;
    gap: var(--space-12); /* Further increased spacing between sections */
    overflow: visible; /* Allow button hover effects to display properly */
  }

  .navbar-spacer {
    flex: 1; /* Takes up remaining space to push right elements to the right */
  }

  .nav-links {
    display: flex;
    align-items: center;
    gap: var(--space-6);
  }

  .nav-link {
    color: var(--text-color);
    text-decoration: none;
    padding: var(--space-2) var(--space-4);
    border-radius: var(--radius-md);
    transition: all var(--duration-base) ease;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    background: none;
    border: none;
    font-family: inherit;
    font-size: var(--font-size-base);
    cursor: pointer;
    position: relative;
    font-weight: var(--font-weight-medium);
    /* Load-bearing for issue #754 item 3: "Transcript Search must render horizontally,
     * not stacked over two lines". `white-space` inherits, so this covers .nav-label
     * (the span that actually holds the text) without a second declaration. Removing it
     * would let every two-word label wrap the moment the row is tight — the exact
     * treatment the reviewer rejected. */
    white-space: nowrap;
  }

  .nav-link:hover {
    background-color: var(--navbar-hover);
    color: var(--primary-on-surface);
  }

  .nav-link.active {
    color: var(--primary-on-surface);
    background-color: var(--navbar-hover);
  }

  /* Focus states for accessibility */
  .nav-link:focus {
    outline: 2px solid var(--focus-ring-color);
    outline-offset: 2px;
  }

  /* Responsive adjustments for mobile */
  @media (max-width: 768px) {
    .nav-links {
      gap: var(--space-2);
    }

    .nav-link {
      padding: var(--space-1-5) var(--space-3);
      font-size: 0.9rem;
    }
  }

  /* High contrast mode support */
  @media (prefers-contrast: more) {
    .nav-link:hover {
      border: 1px solid var(--primary-color);
    }
  }

  /* Reduced motion support */
  @media (prefers-reduced-motion: reduce) {
    .nav-link {
      transition: none;
    }
  }

  .theme-toggle-container {
    display: flex;
    align-items: center;
    margin: 0 var(--space-2);
  }

  .notifications-btn {
    position: relative;
    background: none;
    border: none;
    padding: var(--space-2);
    border-radius: var(--radius-round);
    cursor: pointer;
    color: var(--text-color);
    display: flex;
    align-items: center;
    justify-content: center;
    transition: background-color var(--duration-base);
  }

  .notifications-btn:hover {
    background-color: var(--navbar-hover);
  }

  .notification-badge {
    position: absolute;
    top: -5px;
    inset-inline-end: -5px;
    background-color: var(--error-solid);
    color: var(--text-on-solid);
    width: 18px;
    height: 18px;
    font-size: 0.7rem;
    display: flex;
    align-items: center;
    justify-content: center;
    border-radius: var(--radius-round);
    font-weight: var(--font-weight-semibold);
  }

  .mobile-toggle {
    display: none;
  }

  .mobile-overlay {
    display: none;
  }

  @media (max-width: 768px) {
    .mobile-overlay {
      display: block;
      position: fixed;
      inset: 0;
      z-index: calc(var(--z-dropdown) + 99);
      background: var(--modal-backdrop);
    }
  }

  /* Reduce gap, hide username, keep nav labels.
     MEASURED, not guessed: at full spacing with the username shown the navbar
     needed 1435px for "Chat" — it used to start at 1200px and the bar simply
     overflowed the viewport from 1201px to 1434px, clipping the user menu
     off-screen (issue #452).
     ⚠️ RE-MEASURED for issue #754 ("Chat" → "AI chat"/localized equivalents):
     an offline canvas measurement (`.nav-link`'s exact font: 500 16px
     system-ui stack) puts the widest real translation — Japanese "AIチャット"
     — ~45px wider than the old English "Chat" (79.65px vs 34.75px genuinely
     rendered; German/Russian/Arabic all land in the 55-63px range, well under
     that). 1435 + 45 ≈ 1480px of required width, which left only ~20px of
     headroom under the old 1500px threshold — too tight given this was an
     offline estimate, not a live-DOM measurement (no dev stack was available
     to this pass; needs a live sweep to confirm). Raised to 1560px for
     headroom back in line with the original ~65px margin.
     ⚠️ This threshold is coordinated with the identical one in
     navbar/UserDropdown.svelte, which hides `.username`. Both must move
     together, and both must move UP whenever a nav item is added or a label
     widens. */
  @media (max-width: 1560px) {
    .navbar-container {
      gap: var(--space-6);
      padding: var(--space-2) var(--space-4);
    }
  }

  /* Icon-only nav links, tighter layout.
     Reduced spacing with full text labels needed 1227px for "Chat", so this
     tier started at 1280 rather than the old 1024 — between 1025 and 1226 the
     bar overflowed here too, which is why raising only the tier above would
     not have fixed it.
     ⚠️ RE-MEASURED for issue #754 on the same basis as the threshold above:
     1227 + ~45px (widest measured translation) ≈ 1272px required, versus 53px
     of headroom under the old 1280px value. Raised to 1330px to restore
     comparable headroom. Same offline-estimate caveat applies — confirm with
     a live `NAVBAR_SWEEP_WIDTHS` sweep. */
  @media (max-width: 1330px) {
    .navbar-container {
      gap: var(--space-4);
    }

    .nav-links {
      gap: var(--space-3);
    }

    .nav-link {
      padding: var(--space-1-5) var(--space-2-5);
      font-size: var(--font-size-md);
    }

    /* Icon-only nav links on tablet portrait */
    .nav-label {
      display: none;
    }
  }

  @media (max-width: 768px) {
    .navbar-container {
      gap: var(--space-2);
      padding: var(--space-2);
    }

    .nav-links {
      display: none;
    }

    .nav-links.open {
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: var(--space-1);
      position: fixed;
      top: calc(60px + env(safe-area-inset-top, 0px));
      inset-inline: 0;
      background: var(--navbar-bg);
      border-bottom: 1px solid var(--border-color);
      padding: var(--space-3) var(--space-4);
      z-index: calc(var(--z-dropdown) + 100);
      box-shadow: var(--shadow-lg);
      max-height: calc(100vh - 60px - env(safe-area-inset-top, 0px));
      max-height: calc(100dvh - 60px - env(safe-area-inset-top, 0px));
      overflow-y: auto;
    }

    /* The open menu is a full-width list: bring back the labels the <=1330px icon-only
       tier hides, or each row is a lone icon in a 358px-wide tap target. */
    .nav-links.open .nav-label {
      display: inline;
    }

    /* Make nav items full-width in mobile menu */
    .nav-links.open :global(.nav-link),
    .nav-links.open :global(.nav-btn) {
      width: 100%;
      justify-content: flex-start;
      padding: var(--space-3) var(--space-4);
      min-height: 44px;
    }

    .mobile-toggle {
      display: block;
    }

    .mobile-toggle button {
      background: transparent;
      border: none;
      cursor: pointer;
      color: var(--text-color);
      min-width: 44px;
      min-height: 44px;
      display: flex;
      align-items: center;
      justify-content: center;
    }

    /* Mobile: user dropdown flows inline in the mobile menu.
       These reach into the child UserDropdown component, hence :global(). */
    .nav-links.open :global(.user-dropdown) {
      width: 100%;
    }

    .nav-links.open :global(.user-button) {
      width: 100%;
      justify-content: flex-start;
      padding: var(--space-3) var(--space-4);
      min-height: 44px;
      gap: var(--space-2);
    }

    /* Show username in the mobile menu for clarity */
    .nav-links.open :global(.username) {
      display: inline;
    }

    .nav-links.open :global(.dropdown-icon) {
      display: inline;
      margin-inline-start: auto;
    }

    .nav-links.open :global(.dropdown-menu) {
      position: relative;
      width: 100%;
      top: auto;
      inset-inline-end: auto;
      box-shadow: none;
      border: none;
      border-top: 1px solid var(--border-color);
      border-radius: 0;
      margin-top: var(--space-1);
      background: transparent;
    }

    .nav-links.open :global(.dropdown-item) {
      width: 100%;
      min-height: 44px;
      display: flex;
      align-items: center;
      margin: 0;
      border-radius: var(--radius-md);
      padding: var(--space-3) var(--space-4);
    }

    .nav-links.open :global(.dropdown-header) {
      padding: var(--space-3) var(--space-4);
    }

    .nav-links.open :global(.dropdown-divider) {
      margin: var(--space-1) 0;
    }
  }

  /* Extra-small screens (iPhone SE, 375px and below) */
  @media (max-width: 480px) {
    .navbar-container {
      gap: var(--space-1);
      padding: var(--space-2) var(--space-1-5);
    }

    .recording-time {
      display: none;
    }

    .recording-indicator {
      padding: var(--space-1-5) var(--space-2);
    }

    .theme-toggle-container {
      margin: 0 var(--space-0-5);
    }
  }

  /* Recording Container and Indicator Styles */
  .recording-container {
    position: relative;
  }

  .recording-indicator {
    position: relative;
    border-radius: var(--radius-lg);
    padding: var(--space-2) var(--space-3);
    cursor: pointer;
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-family: inherit;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
    transition: all var(--duration-slow) ease;
    overflow: hidden;
  }

  /* Studio-style recording status colors */
  .recording-indicator.recording-live {
    background: rgba(var(--error-color-rgb), 0.15);
    border: 1px solid rgba(var(--error-color-rgb), 0.4);
    color: var(--error-text);
  }

  .recording-indicator.recording-live:hover {
    background: rgba(var(--error-color-rgb), 0.2);
    border-color: rgba(var(--error-color-rgb), 0.5);
    transform: scale(1.02);
    box-shadow: var(--shadow-danger-hover);
  }

  .recording-indicator.recording-standby {
    background: rgba(var(--success-color-rgb), 0.15);
    border: 1px solid rgba(var(--success-color-rgb), 0.4);
    color: var(--success-text);
  }

  .recording-indicator.recording-standby:hover {
    background: rgba(var(--success-color-rgb), 0.2);
    border-color: rgba(var(--success-color-rgb), 0.5);
    transform: scale(1.02);
    box-shadow: 0 4px 8px rgba(var(--success-color-rgb), 0.3);
  }

  .recording-pulse {
    position: absolute;
    top: 6px;
    inset-inline-start: 6px;
    width: 6px;
    height: 6px;
    border-radius: var(--radius-round);
    animation: recordingPulse 2s infinite ease-in-out;
  }

  /* Pulse colors for different recording states */
  .recording-pulse.recording-live {
    background: var(--error-color);
    animation: recording-pulse-live 1.5s infinite ease-in-out;
  }

  .recording-pulse.recording-standby {
    background: var(--success-color);
    animation: none; /* No pulse for standby/paused/stopped */
    opacity: 1;
  }

  .mic-icon {
    flex-shrink: 0;
    z-index: var(--z-base);
    color: currentcolor; /* Use the current button color */
  }

  .recording-time {
    font-family:
      system-ui,
      -apple-system,
      sans-serif;
    font-variant-numeric: tabular-nums;
    font-weight: var(--font-weight-semibold);
    font-size: var(--font-size-sm);
    letter-spacing: 0.5px;
    min-width: 60px; /* Reserve space for HH:MM:SS */
    text-align: center;
    display: inline-block;
    color: currentcolor; /* Use the current button color */
  }

  /* Professional recording studio pulse animations */
  @keyframes recording-pulse-live {
    0%,
    100% {
      opacity: 1;
      transform: scale(1);
      box-shadow: 0 0 0 0 rgba(var(--error-color-rgb), 0.7);
    }
    50% {
      opacity: 0.6;
      transform: scale(1.2);
      box-shadow: 0 0 0 8px rgba(var(--error-color-rgb), 0);
    }
  }

  /* Accessibility and reduced motion */
  @media (prefers-reduced-motion: reduce) {
    .recording-pulse {
      animation: none;
      opacity: 1;
    }

    .recording-indicator:hover {
      transform: none;
    }
  }

  /* High contrast mode support */
  @media (prefers-contrast: more) {
    .recording-indicator {
      border-width: 2px;
      background: rgba(var(--error-color-rgb), 0.2);
    }

    .recording-indicator:hover {
      background: rgba(var(--error-color-rgb), 0.3);
    }
  }

  /* Recording Controls Popup Styles */
  .recording-controls-popup {
    position: absolute;
    top: calc(100% + 12px);
    left: 50%;
    transform: translateX(-50%);
    background: var(--background-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-2xl);
    box-shadow: var(--shadow-xl);
    padding: var(--space-4);
    min-width: 200px;
    z-index: calc(var(--z-dropdown) + 1);
    animation: slide-in 0.2s ease-out;
  }

  /* Speech bubble triangle */
  .recording-controls-popup::before {
    content: '';
    position: absolute;
    top: -8px;
    left: 50%;
    transform: translateX(-50%);
    width: 0;
    height: 0;
    border-inline-start: 8px solid transparent;
    border-inline-end: 8px solid transparent;
    border-bottom: 8px solid var(--border-color);
  }

  .recording-controls-popup::after {
    content: '';
    position: absolute;
    top: -7px;
    left: 50%;
    transform: translateX(-50%);
    width: 0;
    height: 0;
    border-inline-start: 7px solid transparent;
    border-inline-end: 7px solid transparent;
    border-bottom: 7px solid var(--background-color);
  }

  .popup-header {
    margin-bottom: var(--space-3);
    padding-bottom: var(--space-3);
    border-bottom: 1px solid var(--border-color);
  }

  .recording-status {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: 0.9rem;
    font-weight: var(--font-weight-semibold);
  }

  .status-dot {
    width: 8px;
    height: 8px;
    border-radius: var(--radius-round);
    flex-shrink: 0;
  }

  .status-dot.recording {
    background: var(--error-solid);
    animation: recordingPulse 2s infinite ease-in-out;
  }

  .status-dot.paused {
    background: var(--warning-color);
  }

  .status-dot.completed {
    background: var(--success-color);
  }

  .status-dot.idle {
    background: var(--text-secondary);
  }

  .duration {
    color: var(--text-secondary);
    font-family:
      system-ui,
      -apple-system,
      sans-serif;
    font-variant-numeric: tabular-nums;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    margin-inline-start: auto;
    min-width: 64px; /* Reserve space for HH:MM:SS */
    text-align: end;
    display: inline-block;
  }

  .popup-controls {
    display: flex;
    gap: var(--space-2);
    justify-content: center;
  }

  .control-btn {
    background: var(--card-background);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    padding: var(--space-2);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--text-color);
  }

  .control-btn:hover {
    background: var(--hover-color);
    border-color: var(--primary-color);
    color: var(--primary-on-surface);
    transform: scale(1.02);
  }

  .pause-btn:hover {
    background: rgba(var(--accent-rgb), 0.1);
    border-color: var(--info-color);
    color: var(--primary-on-surface);
  }

  .stop-btn:hover {
    background: var(--error-bg);
    border-color: var(--error-color);
    color: var(--error-text);
  }

  .upload-btn:hover {
    background: var(--success-bg);
    border-color: var(--success-color);
    color: var(--success-text);
  }

  .delete-btn:hover {
    background: var(--error-bg);
    border-color: var(--error-dark);
    color: var(--error-text);
  }

  .modal-btn:hover {
    background: var(--hover-color);
    border-color: var(--primary-color);
    color: var(--primary-on-surface);
  }

  .modal-btn:hover svg {
    color: var(--primary-on-surface);
    stroke: var(--primary-on-surface);
    opacity: 1;
  }

  /* Responsive design */
  @media (max-width: 768px) {
    .recording-controls-popup {
      min-width: 180px;
      /* Keep centered positioning on mobile */
    }

    .control-btn {
      padding: var(--space-1-5);
    }

    /* Adjust triangle for smaller screens */
    .recording-controls-popup::before,
    .recording-controls-popup::after {
      border-inline-start-width: 6px;
      border-inline-end-width: 6px;
    }

    .recording-controls-popup::before {
      border-bottom-width: 6px;
    }

    .recording-controls-popup::after {
      border-bottom-width: 5px;
      top: -5px;
    }
  }
</style>
