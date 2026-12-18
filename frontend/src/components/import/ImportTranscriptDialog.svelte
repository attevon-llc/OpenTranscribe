<!--
  ImportTranscriptDialog.svelte — bring in a transcript that did not come from our speech
  recognition (#797).

  The dialog is built from `GET /imports/formats` (the formats, their extensions, how each names
  speakers, the size limit), so it keeps no list of its own. It says up front what a transcript
  with no media can and cannot do, checks the size before uploading, and reports what the server
  found (lines, speakers) so a one-speaker import of a meeting is visible.
-->
<script lang="ts">
  import { createEventDispatcher, onMount } from 'svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import { t, locale } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';
  import {
    acceptedExtensions,
    formatForFileName,
    getTranscriptFormats,
    IMPORT_REASON_KEYS,
    importReasonCode,
    importTranscript,
    type TranscriptFormat,
    type TranscriptFormats,
    type TranscriptImportAccepted,
  } from '$lib/api/imports';
  import { CollectionsApi } from '$lib/api/collections';
  import type { Collection } from '$lib/types/collection';
  import { getTranscriptionSystemDefaults } from '$lib/api/transcriptionSettings';
  import { languageChoices } from '$lib/fileDetail/reprocessStages';
  import { localizeLanguages } from '$lib/i18n/backendLabels';
  import { getErrorStatus, getErrorMessage } from '$lib/utils/apiError';
  import { formatFileSize } from '$lib/utils/formatting';

  export let isOpen = false;
  export let onClose: () => void = () => {};

  const dispatch = createEventDispatcher<{ imported: TranscriptImportAccepted }>();

  let formats: TranscriptFormats | null = null;
  let languages: [string, string][] = [];
  let loadFailed = false;

  let file: File | null = null;
  let formatToken = '';
  let prefixNames = false;
  let title = '';
  let language = '';
  let recordedDate = '';
  let runSummary = true;
  let collections: Collection[] = [];
  let collectionUuid = '';
  let busy = false;
  let errorMessage = '';
  let fileInput: HTMLInputElement | null = null;

  $: formatList = formats?.formats ?? [];
  $: chosenFormat = formatList.find((f) => f.token === formatToken) ?? null;
  $: maxBytes = formats?.max_bytes ?? 0;
  $: tooLarge = file !== null && maxBytes > 0 && file.size > maxBytes;
  $: canImport = file !== null && formatToken !== '' && !tooLarge && !busy && formats !== null;
  $: extensionList = formatList.flatMap((f) => f.extensions).join(', ');

  onMount(async () => {
    try {
      formats = await getTranscriptFormats();
    } catch {
      loadFailed = true;
    }
    try {
      const defaults = await getTranscriptionSystemDefaults();
      const localized = localizeLanguages($t, $locale, defaults.available_source_languages);
      languages = languageChoices(localized).filter(([code]) => code !== 'auto');
    } catch {
      // The language is optional: without the list the field is left out, the import still works.
      languages = [];
    }
    try {
      collections = await CollectionsApi.list();
    } catch {
      // Optional too: without the list the file is simply not added to a collection.
      collections = [];
    }
  });

  function chooseFile(event: Event) {
    const picked = (event.currentTarget as HTMLInputElement).files?.[0] ?? null;
    file = picked;
    errorMessage = '';
    if (picked) {
      const guess: TranscriptFormat | null = formatForFileName(picked.name, formatList);
      if (guess) formatToken = guess.token;
    }
  }

  function errorFor(error: unknown): string {
    const reason = importReasonCode(error);
    if (reason && reason !== 'too_large') {
      return $t('importTranscript.errorUnreadable', { reason: $t(IMPORT_REASON_KEYS[reason]) });
    }
    if (getErrorStatus(error) === 413) {
      return $t('importTranscript.errorTooLarge', { size: formatFileSize(maxBytes) });
    }
    if (getErrorStatus(error) === 422) {
      return $t('importTranscript.errorUnreadable', {
        reason: getErrorMessage(error, ''),
      });
    }
    return getErrorMessage(error, $t('importTranscript.errorFailed'));
  }

  async function submit() {
    if (!canImport || !file) return;
    busy = true;
    errorMessage = '';
    try {
      const accepted = await importTranscript(file, {
        format: formatToken,
        title,
        language,
        recordedDate,
        speakerPrefixNames: chosenFormat?.speaker_source === 'name_prefix' && prefixNames,
        runSummary,
        collectionUuid,
      });
      toastStore.success(
        $t('importTranscript.started', {
          segments: accepted.segment_count,
          speakers: accepted.speaker_count,
        })
      );
      if (accepted.duplicate_cues > 0) {
        toastStore.info($t('importTranscript.duplicateCues', { count: accepted.duplicate_cues }));
      }
      if (accepted.speaker_count === 1 && chosenFormat?.speaker_source === 'name_prefix') {
        toastStore.info($t('importTranscript.oneSpeakerNote'));
      }
      dispatch('imported', accepted);
      onClose();
    } catch (error) {
      errorMessage = errorFor(error);
    } finally {
      busy = false;
    }
  }
</script>

<BaseModal
  {isOpen}
  title={$t('importTranscript.title')}
  size="lg"
  closeOnBackdropClick={false}
  {onClose}
>
  <div class="import-body" data-testid="import-transcript-dialog">
    <p class="intro">{$t('importTranscript.intro')}</p>

    <section class="capabilities" aria-labelledby="import-capabilities-title">
      <h3 id="import-capabilities-title">{$t('importTranscript.capabilitiesTitle')}</h3>
      <p><strong>{$t('importTranscript.canLabel')}</strong> {$t('importTranscript.canText')}</p>
      <p>
        <strong>{$t('importTranscript.cannotLabel')}</strong>
        {$t('importTranscript.cannotText')}
      </p>
    </section>

    {#if loadFailed}
      <p class="error" role="alert">{$t('importTranscript.errorLoadFormats')}</p>
    {:else}
      <div class="field">
        <label for="import-file">{$t('importTranscript.fileLabel')}</label>
        <div class="file-row">
          <button type="button" class="btn btn-secondary" on:click={() => fileInput?.click()}>
            {$t('importTranscript.chooseFile')}
          </button>
          <span class="file-name" data-testid="import-file-name">
            {file ? `${file.name} (${formatFileSize(file.size)})` : $t('importTranscript.noFile')}
          </span>
        </div>
        <input
          id="import-file"
          class="sr-only"
          type="file"
          accept={formats ? acceptedExtensions(formatList) : ''}
          bind:this={fileInput}
          on:change={chooseFile}
        />
        {#if formats}
          <p class="hint" data-testid="import-limits">
            {$t('importTranscript.accepted', {
              extensions: extensionList,
              size: formatFileSize(maxBytes),
            })}
          </p>
        {/if}
        {#if tooLarge}
          <p class="error" role="alert">
            {$t('importTranscript.errorTooLarge', { size: formatFileSize(maxBytes) })}
          </p>
        {/if}
      </div>

      <div class="field">
        <label for="import-format">{$t('importTranscript.formatLabel')}</label>
        <select id="import-format" bind:value={formatToken} disabled={!formats}>
          <option value="" disabled>{$t('importTranscript.formatPlaceholder')}</option>
          {#each formatList as format (format.token)}
            <option value={format.token}>
              {format.label} ({format.extensions.join(', ')})
            </option>
          {/each}
        </select>
        {#if chosenFormat}
          <p class="hint" data-testid="import-format-hint">
            {#if chosenFormat.speaker_source === 'voice_tags'}
              {$t('importTranscript.speakersVoiceTags')}
            {:else if chosenFormat.speaker_source === 'speaker_table'}
              {$t('importTranscript.speakersTable')}
            {:else}
              {$t('importTranscript.speakersNamePrefix')}
            {/if}
          </p>
        {/if}
      </div>

      {#if chosenFormat?.speaker_source === 'name_prefix'}
        <label class="check">
          <input type="checkbox" bind:checked={prefixNames} />
          <span>
            {$t('importTranscript.prefixNames')}
            <small>{$t('importTranscript.prefixNamesHint')}</small>
          </span>
        </label>
      {/if}

      <div class="field">
        <label for="import-title">{$t('importTranscript.titleLabel')}</label>
        <input
          id="import-title"
          type="text"
          maxlength="255"
          bind:value={title}
          placeholder={$t('importTranscript.titlePlaceholder')}
        />
      </div>

      <div class="field-row">
        {#if languages.length}
          <div class="field">
            <label for="import-language">{$t('importTranscript.languageLabel')}</label>
            <select id="import-language" bind:value={language}>
              <option value="">{$t('importTranscript.languageUnspecified')}</option>
              {#each languages as [code, name] (code)}
                <option value={code}>{name}</option>
              {/each}
            </select>
          </div>
        {/if}
        <div class="field">
          <label for="import-date">{$t('importTranscript.dateLabel')}</label>
          <input id="import-date" type="date" bind:value={recordedDate} />
        </div>
      </div>
      <p class="hint">{$t('importTranscript.dateHint')}</p>

      {#if collections.length}
        <div class="field">
          <label for="import-collection">{$t('importTranscript.collectionLabel')}</label>
          <select id="import-collection" bind:value={collectionUuid}>
            <option value="">{$t('importTranscript.collectionNone')}</option>
            {#each collections as collection (collection.uuid)}
              <option value={collection.uuid}>{collection.name}</option>
            {/each}
          </select>
        </div>
      {/if}

      <label class="check">
        <input type="checkbox" bind:checked={runSummary} />
        <span>
          {$t('importTranscript.runSummary')}
          <small>{$t('importTranscript.runSummaryHint')}</small>
        </span>
      </label>
    {/if}

    {#if errorMessage}
      <p class="error" role="alert" data-testid="import-error">{errorMessage}</p>
    {/if}
  </div>

  <svelte:fragment slot="footer">
    <button type="button" class="btn btn-secondary" on:click={onClose}>
      {$t('common.cancel')}
    </button>
    <button type="button" class="btn btn-primary" disabled={!canImport} on:click={submit}>
      {busy ? $t('importTranscript.importing') : $t('importTranscript.import')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .import-body {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .intro {
    margin: 0;
    color: var(--text-secondary);
    line-height: 1.5;
  }

  .capabilities {
    padding: var(--space-3) var(--space-4);
    background: var(--color-info-bg);
    border: 1px solid var(--color-info-border);
    border-radius: var(--radius-md);
    font-size: var(--font-size-md);
    color: var(--text-color);
  }

  .capabilities h3 {
    margin: 0 0 var(--space-2);
    font-size: var(--font-size-md);
  }

  .capabilities p {
    margin: 0 0 var(--space-1-5);
    line-height: 1.5;
  }

  .capabilities p:last-child {
    margin-bottom: 0;
  }

  .field {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
    flex: 1;
    min-width: 0;
  }

  .field-row {
    display: flex;
    gap: var(--space-4);
    flex-wrap: wrap;
  }

  label {
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
  }

  .file-row {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    flex-wrap: wrap;
  }

  .file-name {
    color: var(--text-secondary);
    overflow-wrap: anywhere;
  }

  .hint {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    line-height: 1.5;
  }

  .check {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2-5);
    font-weight: var(--font-weight-regular);
    cursor: pointer;
  }

  .check input {
    margin-top: var(--space-1);
    accent-color: var(--primary-color);
  }

  .check small {
    display: block;
    color: var(--text-secondary);
    font-size: var(--font-size-sm);
    line-height: 1.5;
  }

  .error {
    margin: 0;
    color: var(--error-text);
    font-size: var(--font-size-md);
  }
</style>
