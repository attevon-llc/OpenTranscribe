<script lang="ts">
  /**
   * The navbar's recording indicator and its controls popup: shown while a recording exists,
   * with pause/resume, stop, upload or delete of the finished take, and a link to the full
   * recorder. State lives in `recordingStore`; this component owns only the popup.
   */
  import { onMount, onDestroy } from 'svelte';
  import { resolve } from '$app/paths';
  import { goto } from '$app/navigation';
  import { formatDuration } from '$lib/utils/formatting';
  import { showNotificationsPanel } from '$stores/notifications/notificationsPanel';
  import { recordingStore, recordingManager } from '$stores/live/recording';
  import { uploadsStore } from '$stores/upload/uploads';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';

  let showRecordingControls = false;

  $: hasActiveRecording = $recordingStore.hasActiveRecording;
  $: isRecording = $recordingStore.isRecording;
  $: recordingDuration = $recordingStore.recordingDuration;
  $: isPaused = $recordingStore.isPaused;
  $: recordedBlob = $recordingStore.recordedBlob;

  /**
   * Toggle recording controls popup
   */
  function toggleRecordingControls(event: MouseEvent) {
    event.stopPropagation();
    showRecordingControls = !showRecordingControls;
    // Close notifications panel when opening recording controls
    if (showRecordingControls && $showNotificationsPanel) {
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
   * @param event - The mouse event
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

  onMount(() => {
    document.addEventListener('click', handleClickOutside);
  });

  onDestroy(() => {
    document.removeEventListener('click', handleClickOutside);
  });
</script>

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

<style>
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

  /* Extra-small screens (iPhone SE, 375px and below) */
  @media (max-width: 480px) {
    .recording-time {
      display: none;
    }

    .recording-indicator {
      padding: var(--space-1-5) var(--space-2);
    }
  }
</style>
