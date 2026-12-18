<script lang="ts">
  import type { MediaFileDetail } from '$lib/types/media';
  import { createEventDispatcher } from 'svelte';
  import { t } from '$stores/app/locale';
  import Spinner from '$components/ui/Spinner.svelte';
  import { supportSessionGate } from '$stores/supportAccess/supportSession';
  import { demoMode } from '$stores/demo/demo';
  import { capabilities, isCapabilityEnabled } from '$stores/app/capabilities';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { anchoredPanel } from '$lib/actions/anchoredPanel';
  import FrozenNote from '$components/legalHold/FrozenNote.svelte';
  import { fileFrozen } from '$lib/legalHold/fileHoldContext';

  export let file: MediaFileDetail | null = null;
  export let diarizationDisabled: boolean = false;
  export let isEditingSpeakers: boolean = false;
  export let isDownloading: boolean = false;
  export let currentDownload: { status?: string } | undefined = undefined;
  export let isVideoFile: boolean = false;
  export let canEmbedSubtitles: boolean = false;
  /** A DOCX/PDF export is rendering on the server; the two document entries wait for it. */
  export let documentBusy: boolean = false;

  // DOCX/PDF are server-gated by the `exports.documents` capability (the route 404s without it).
  $: documentsEnabled = isCapabilityEnabled($capabilities, 'exports.documents');

  const dispatch = createEventDispatcher();

  // Export dropdown state (click-based for mobile touch support)
  let showExportDropdown = false;
  let exportButton: HTMLButtonElement;
  let downloadButton: HTMLButtonElement;

  function toggleExportDropdown(event: MouseEvent) {
    event.stopPropagation();
    showExportDropdown = !showExportDropdown;
  }

  function closeExportDropdown() {
    showExportDropdown = false;
  }

  let showDownloadDropdown = false;

  function toggleDownloadDropdown(event: MouseEvent) {
    event.stopPropagation();
    showDownloadDropdown = !showDownloadDropdown;
  }

  function closeDownloadDropdown() {
    showDownloadDropdown = false;
  }

  // WAI-ARIA APG menu button: Escape closes the open menu and returns focus to its button.
  // On the window, not the panel: focus stays on the trigger after a click, and the panel
  // is re-parented to <body> by anchoredPanel, so a keydown on the panel never fires.
  function onWindowKeydown(event: KeyboardEvent) {
    if (event.key !== 'Escape') return;
    if (showExportDropdown) {
      closeExportDropdown();
      exportButton?.focus();
    } else if (showDownloadDropdown) {
      closeDownloadDropdown();
      downloadButton?.focus();
    }
  }

  function selectDownload(mode: string) {
    closeDownloadDropdown();
    dispatch('download', { mode });
  }

  function exportTranscript(format: string) {
    dispatch('exportTranscript', { format });
  }

  // Speaker edits on a held file are refused (legal-hold design notes): the editor stays
  // reachable to close, never to open, and the reason is printed under the bar.
  const frozen = fileFrozen();

  function toggleSpeakerEditor() {
    dispatch('toggleSpeakerEditor');
  }
</script>

<!-- Close dropdowns on outside click -->
<svelte:window
  on:click={() => {
    closeExportDropdown();
    closeDownloadDropdown();
  }}
  on:keydown={onWindowKeydown}
/>

<div class="transcript-actions">
  <!-- A support session cannot export (the server refuses it, and so does the UI). -->
  {#if !$supportSessionGate.active}
    <div class="export-dropdown" class:open={showExportDropdown}>
      <button
        bind:this={exportButton}
        class="export-transcript-button"
        title={$t('transcript.exportTitle')}
        on:click={toggleExportDropdown}
      >
        <MenuIcon name="export-file" size={16} />
        {#if documentBusy}{$t('documentExport.preparing')}{:else}{$t('transcript.export')}{/if}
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
          aria-hidden="true"
        >
          <polyline points="6 9 12 15 18 9"></polyline>
        </svg>
      </button>
      {#if showExportDropdown}
        <div
          role="presentation"
          class="export-dropdown-content"
          data-testid="export-menu"
          use:anchoredPanel={{ anchor: exportButton, width: 'content' }}
          on:click|stopPropagation
        >
          <button
            on:click={() => {
              exportTranscript('txt');
              closeExportDropdown();
            }}
            title={$t('transcript.exportTextTitle')}
          >
            <MenuIcon name="format-txt" size={16} />
            {$t('transcript.exportText')}
          </button>
          <button
            on:click={() => {
              exportTranscript('json');
              closeExportDropdown();
            }}
            title={$t('transcript.exportJsonTitle')}
          >
            <MenuIcon name="format-json" size={16} />
            {$t('transcript.exportJson')}
          </button>
          <button
            on:click={() => {
              exportTranscript('csv');
              closeExportDropdown();
            }}
            title={$t('transcript.exportCsvTitle')}
          >
            <MenuIcon name="format-csv" size={16} />
            {$t('transcript.exportCsv')}
          </button>
          <button
            on:click={() => {
              exportTranscript('srt');
              closeExportDropdown();
            }}
            title={$t('transcript.exportSrtTitle')}
          >
            <MenuIcon name="format-srt" size={16} />
            {$t('transcript.exportSrt')}
          </button>
          <button
            on:click={() => {
              exportTranscript('vtt');
              closeExportDropdown();
            }}
            title={$t('transcript.exportVttTitle')}
          >
            <MenuIcon name="format-vtt" size={16} />
            {$t('transcript.exportVtt')}
          </button>
          <button
            on:click={() => {
              exportTranscript('md');
              closeExportDropdown();
            }}
            title={$t('transcript.exportMarkdownTitle')}
          >
            <MenuIcon name="format-md" size={16} />
            {$t('transcript.exportMarkdown')}
          </button>
          {#if documentsEnabled}
            <button
              disabled={documentBusy}
              on:click={() => {
                exportTranscript('docx');
                closeExportDropdown();
              }}
              title={$t('transcript.exportDocxTitle')}
            >
              <MenuIcon name="format-docx" size={16} />
              {$t('transcript.exportDocx')}
            </button>
            <button
              disabled={documentBusy}
              on:click={() => {
                exportTranscript('pdf');
                closeExportDropdown();
              }}
              title={$t('transcript.exportPdfTitle')}
            >
              <MenuIcon name="format-pdf" size={16} />
              {$t('transcript.exportPdf')}
            </button>
          {/if}
        </div>
      {/if}
    </div>
  {/if}

  {#if !diarizationDisabled && !$supportSessionGate.readOnly}
    <button
      class="edit-speakers-button"
      on:click={toggleSpeakerEditor}
      disabled={$demoMode || ($frozen && !isEditingSpeakers)}
      aria-describedby={$frozen ? 'transcript-actions-frozen-note' : undefined}
      title={$demoMode
        ? $t('demo.readOnlyTooltip')
        : $frozen
          ? $t('holds.frozenControl')
          : $t('transcript.editSpeakersTitle')}
    >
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
        <path d="M12 20h9"></path>
        <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
      </svg>
      {isEditingSpeakers ? $t('transcript.hideSpeakerEditor') : $t('transcript.editSpeakers')}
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
        <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"></path>
        <circle cx="12" cy="7" r="4"></circle>
      </svg>
    </button>
  {/if}

  {#if file && file.download_url && !$supportSessionGate.active}
    <div class="export-dropdown download-dropdown" class:open={showDownloadDropdown}>
      <button
        bind:this={downloadButton}
        class="action-button download-button"
        class:downloading={isDownloading}
        class:processing={currentDownload?.status === 'processing'}
        disabled={isDownloading}
        on:click={toggleDownloadDropdown}
        title={isDownloading ? $t('transcript.processing') : $t('transcript.download')}
      >
        {#if isDownloading}
          <Spinner size="inline" color="currentColor" />
          {currentDownload?.status === 'preparing'
            ? $t('transcript.preparing')
            : $t('transcript.processing')}
        {:else}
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
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
            <polyline points="7 10 12 15 17 10"></polyline>
            <line x1="12" y1="15" x2="12" y2="3"></line>
          </svg>
          {$t('transcript.download')}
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
            <polyline points="6 9 12 15 18 9"></polyline>
          </svg>
        {/if}
      </button>
      {#if showDownloadDropdown && !isDownloading}
        <div
          role="presentation"
          class="export-dropdown-content"
          data-testid="download-menu"
          use:anchoredPanel={{ anchor: downloadButton, width: 'content', edge: 'end' }}
          on:click|stopPropagation
        >
          {#if canEmbedSubtitles}
            <button on:click={() => selectDownload('video_subtitles')}>
              <MenuIcon name="video-subtitles" size={16} />
              {$t('transcript.downloadVideoSubtitles')}
            </button>
          {/if}
          {#if isVideoFile}
            <button on:click={() => selectDownload('video_original')}>
              <MenuIcon name="video-original" size={16} />
              {$t('transcript.downloadOriginalVideo')}
            </button>
          {/if}
          <div class="download-dropdown-label">{$t('transcript.downloadAudio')}</div>
          <button on:click={() => selectDownload('audio_mp3')}>
            <MenuIcon name="audio-mp3" size={16} />
            {$t('transcript.downloadAudioMp3')}
          </button>
          <button on:click={() => selectDownload('audio_wav')}>
            <MenuIcon name="audio-wav" size={16} />
            {$t('transcript.downloadAudioWav')}
          </button>
          <button on:click={() => selectDownload('audio_original')}>
            <MenuIcon name="audio-original" size={16} />
            {$t('transcript.downloadAudioOriginal')}
          </button>
        </div>
      {/if}
    </div>
  {/if}
</div>
{#if $frozen && !diarizationDisabled && !$supportSessionGate.readOnly}
  <FrozenNote id="transcript-actions-frozen-note" />
{/if}

<style>
  .transcript-actions {
    display: flex;
    gap: var(--space-3);
    margin-top: var(--space-4);
    flex-wrap: wrap;
  }

  .export-dropdown {
    position: relative;
    display: inline-block;
  }

  .export-transcript-button,
  .edit-speakers-button,
  .action-button {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2-5) var(--space-4);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    color: var(--text-color);
    text-decoration: none;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
  }

  .export-transcript-button:hover,
  .edit-speakers-button:hover,
  .action-button:hover {
    background: var(--surface-hover);
    border-color: var(--border-hover);
  }

  /* Placed by anchoredPanel: fixed on <body>, flips above, scrolls when short on room. */
  .export-dropdown-content {
    overflow-y: auto;
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: var(--shadow-lg);
    min-width: 200px;
  }

  .export-dropdown-content button {
    display: flex;
    align-items: center;
    gap: var(--space-2-5);
    width: 100%;
    padding: var(--space-2-5) var(--space-4);
    background: none;
    border: none;
    text-align: start;
    color: var(--text-color);
    font-size: var(--font-size-md);
    cursor: pointer;
    transition: background-color var(--duration-base) ease;
  }

  .export-dropdown-content button:hover {
    background: var(--surface-hover);
  }

  .export-dropdown-content button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
    background: none;
  }

  .export-dropdown-content button:first-child {
    border-radius: var(--radius-md) var(--radius-md) 0 0;
  }

  .export-dropdown-content button:last-child {
    border-radius: 0 0 var(--radius-md) var(--radius-md);
  }

  .download-dropdown-label {
    padding: var(--space-2) var(--space-4) var(--space-1);
    font-size: var(--font-size-xs);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
    border-top: 1px solid var(--border-color);
  }

  /* Enhanced download button styles */
  .download-button:disabled {
    opacity: 0.7;
    cursor: not-allowed;
  }

  .download-button.downloading {
    background: var(--primary-color);
    color: var(--text-on-solid);
    border-color: var(--primary-color);
  }

  .download-button.processing {
    background: var(--warning-solid);
    color: var(--text-on-warning);
    border-color: var(--warning-color);
  }

  @media (max-width: 768px) {
    .transcript-actions {
      flex-direction: column;
    }
  }
</style>
