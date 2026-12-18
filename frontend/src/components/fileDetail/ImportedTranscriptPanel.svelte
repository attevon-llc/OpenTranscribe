<!--
  ImportedTranscriptPanel.svelte — what the player block shows for an imported transcript (#797).

  An imported transcript has no audio or video, so there is no player and nothing is fetched for
  one. This says so in the place the player would be, with where the text came from, so the page
  does not look broken. The facts (format name, import date) come from the file detail.
-->
<script lang="ts">
  import { t, locale } from '$stores/app/locale';
  import { formatDate } from '$lib/utils/formatting';
  import type { MediaFileDetail } from '$lib/types/media';

  export let file: Pick<MediaFileDetail, 'import_format' | 'upload_time'> | null = null;
</script>

<div class="imported-panel" data-testid="imported-transcript-panel">
  <svg
    class="imported-icon"
    xmlns="http://www.w3.org/2000/svg"
    width="28"
    height="28"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.75"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
    <polyline points="14 2 14 8 20 8"></polyline>
    <line x1="8" y1="13" x2="16" y2="13"></line>
    <line x1="8" y1="17" x2="14" y2="17"></line>
  </svg>
  <div>
    <h5 class="imported-title">{$t('fileDetail.imported.title')}</h5>
    <p class="imported-text">{$t('fileDetail.imported.noMedia')}</p>
    {#if file?.import_format}
      <p class="imported-source" data-testid="imported-source">
        {$t('fileDetail.imported.source', {
          format: file.import_format,
          date: file.upload_time ? formatDate(file.upload_time, $locale) : $t('common.unknown'),
        })}
      </p>
    {/if}
  </div>
</div>

<style>
  .imported-panel {
    display: flex;
    gap: var(--space-4);
    align-items: flex-start;
    padding: var(--space-4);
    background: var(--surface-color);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    color: var(--text-color);
  }

  .imported-icon {
    flex-shrink: 0;
    color: var(--text-secondary);
  }

  .imported-title {
    margin: 0 0 var(--space-1);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
  }

  .imported-text,
  .imported-source {
    margin: 0;
    font-size: var(--font-size-md);
    line-height: 1.5;
    color: var(--text-secondary);
  }

  .imported-source {
    margin-top: var(--space-1-5);
    font-size: var(--font-size-sm);
  }
</style>
