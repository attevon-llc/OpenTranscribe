<script lang="ts">
  import { galleryStore, galleryState } from '$stores/gallery/gallery';
  import { t } from '$stores/app/locale';
  import { supportSessionGate } from '$stores/supportAccess/supportSession';
  import { demoMode } from '$stores/demo/demo';
  import { onMount } from 'svelte';
  import { toastStore } from '$stores/app/toast';
  import { listenForImportFailures } from '$lib/gallery/galleryTriggers';
  import ImportTranscriptDialog from '$components/import/ImportTranscriptDialog.svelte';

  // The import dialog owns its own state and the file appears through the live `file_created`
  // event, so the gallery page needs no handler for it.
  let showImport = false;

  // The worker cannot finish an import whose staged upload expired: there is no file to show,
  // so say which one to import again.
  onMount(() =>
    listenForImportFailures((filename) =>
      toastStore.error($t('importTranscript.failedLater', { filename }))
    )
  );

  // Normal-mode-only trio (issue #747): row 1 right of the two-row toolbar.
  // "Select items" is NOT here — it lives in `GallerySelectionActions`, beside
  // the count chip in row 2, because entering selection mode expands it in
  // place into the selection toolbar rather than replacing this whole group.
  function handleUploadClick() {
    galleryStore.triggerUpload();
  }
  function handleCollectionsClick() {
    galleryStore.triggerCollections();
  }
  function handleTagsClick() {
    galleryStore.triggerTags();
  }
</script>

<!-- DOM order is Tags, Collections, Import transcript, Add media: Add media is the rightmost, primary action (UX review item 40).
     Upload and creating collections/tags are refused under any support grant. -->
{#if !$galleryState.isSelecting && !$supportSessionGate.active}
  <div class="gallery-primary-actions">
    <button
      class="action-btn tags-btn"
      on:click={handleTagsClick}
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
        aria-hidden="true"
      >
        <path d="M20.59 13.41L13.42 20.58a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"
        ></path>
        <line x1="7" y1="7" x2="7.01" y2="7"></line>
      </svg>
      <span>{$t('nav.tags')}</span>
    </button>
    <button
      class="action-btn collections-btn"
      on:click={handleCollectionsClick}
      title={$t('gallery.bulk.collectionsTooltip')}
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
        aria-hidden="true"
      >
        <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"
        ></path>
      </svg>
      <span>{$t('nav.collections')}</span>
    </button>
    <button
      class="action-btn import-btn"
      on:click={() => (showImport = true)}
      disabled={$demoMode}
      aria-disabled={$demoMode}
      title={$demoMode ? $t('demo.readOnlyTooltip') : $t('importTranscript.entryTooltip')}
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
        aria-hidden="true"
      >
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
        <polyline points="14 2 14 8 20 8"></polyline>
        <line x1="8" y1="13" x2="16" y2="13"></line>
        <line x1="8" y1="17" x2="14" y2="17"></line>
      </svg>
      <span>{$t('importTranscript.entry')}</span>
    </button>
    <button
      class="action-btn upload-btn"
      on:click={handleUploadClick}
      disabled={$demoMode}
      aria-disabled={$demoMode}
      title={$demoMode ? $t('demo.readOnlyTooltip') : $t('gallery.bulk.addMediaTooltip')}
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
        aria-hidden="true"
      >
        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
        <polyline points="17 8 12 3 7 8"></polyline>
        <line x1="12" y1="3" x2="12" y2="15"></line>
      </svg>
      <span>{$t('nav.addMedia')}</span>
    </button>
  </div>
  {#if showImport}
    <ImportTranscriptDialog isOpen={showImport} onClose={() => (showImport = false)} />
  {/if}
{/if}

<style>
  .gallery-primary-actions {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .action-btn {
    color: var(--text-on-solid);
    border: none;
    padding: var(--space-1-5) var(--space-3);
    border-radius: var(--radius-xl);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    cursor: pointer;
    transition: all var(--duration-base) ease;
    display: flex;
    align-items: center;
    gap: var(--space-1-5);
    white-space: nowrap;
    flex-shrink: 0;
    font-family: inherit;
  }

  .action-btn:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .action-btn:hover:not(:disabled) {
    transform: scale(1.02);
  }

  .action-btn:active:not(:disabled) {
    transform: scale(1);
  }

  .action-btn svg {
    width: 14px;
    height: 14px;
    flex-shrink: 0;
  }

  /* Primary action — solid blue */
  .upload-btn {
    background-color: var(--primary-color);
    box-shadow: var(--shadow-primary);
  }

  .upload-btn:hover:not(:disabled) {
    background-color: var(--primary-hover);
    box-shadow: var(--shadow-primary-hover);
  }

  /* Secondary actions — surface with border (not colored) */
  .collections-btn,
  .import-btn,
  .tags-btn {
    background-color: var(--surface-color);
    color: var(--text-color);
    border: 1px solid var(--border-color);
    box-shadow: var(--shadow-xs);
  }

  .collections-btn:hover:not(:disabled),
  .import-btn:hover:not(:disabled),
  .tags-btn:hover:not(:disabled) {
    background-color: var(--button-hover);
    box-shadow: var(--shadow-md);
  }

  @media (max-width: 1200px) {
    .gallery-primary-actions {
      flex-wrap: wrap;
      gap: var(--space-1-5);
    }

    .action-btn {
      padding: var(--space-1-5) var(--space-2-5);
      font-size: var(--font-size-sm);
    }
  }

  @media (max-width: 768px) {
    .action-btn svg {
      width: 16px;
      height: 16px;
    }
  }

  @media (max-width: 480px) {
    .action-btn {
      padding: var(--space-1-5) var(--space-2-5);
      font-size: var(--font-size-xs);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .action-btn {
      transition: none;
    }

    .action-btn:hover:not(:disabled) {
      transform: none;
    }
  }
</style>
