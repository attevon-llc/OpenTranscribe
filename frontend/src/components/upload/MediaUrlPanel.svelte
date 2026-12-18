<script lang="ts">
  import { createEventDispatcher, onMount } from 'svelte';
  import { t } from '$stores/app/locale';
  import { audioQualityLabel, videoQualityLabel } from '$lib/i18n/backendLabels';
  import { toastStore } from '$stores/app/toast';
  import { isOnline } from '$stores/app/network';
  import { getAuthConfigForUrl, type ProtectedMediaAuthConfig } from '$lib/services/configService';
  import {
    getDownloadSettings,
    getDownloadSystemDefaults,
    type DownloadSystemDefaults,
  } from '$lib/api/downloadSettings';
  import Spinner from '$components/ui/Spinner.svelte';
  import LegalDocumentViewer from '$components/legal/LegalDocumentViewer.svelte';
  import { TERMS_KEY, listLegalDocuments } from '$lib/api/legal';

  export let mediaUrl = '';
  export let processingUrl = false;

  const dispatch = createEventDispatcher<{
    urlChange: { url: string };
  }>();

  // Download quality options
  let downloadVideoQuality = '';
  let downloadAudioOnly = false;
  let downloadAudioQuality = '';
  let downloadInitialVideoQuality = '';
  let downloadInitialAudioOnly = false;
  let downloadInitialAudioQuality = '';
  let downloadDefaults: DownloadSystemDefaults | null = null;
  let showDownloadOptions = false;
  let termsAvailable = false;
  let termsOpen = false;

  onMount(() => {
    listLegalDocuments()
      .then((list) => (termsAvailable = list.some((d) => d.key === TERMS_KEY)))
      .catch(() => (termsAvailable = false));
  });

  // Protected media auth
  let currentAuthConfig = null as ProtectedMediaAuthConfig | null;
  let mediaUsername = '';
  let mediaPassword = '';

  $: showProtectedMediaAuth = ((): boolean => {
    try {
      const url = new URL(mediaUrl);
      currentAuthConfig = getAuthConfigForUrl(url);
      return currentAuthConfig?.auth_type === 'user_password';
    } catch {
      currentAuthConfig = null;
      return false;
    }
  })();

  type UrlPayloadExtras = {
    media_username?: string;
    media_password?: string;
    video_quality?: string;
    audio_only?: boolean;
    audio_quality?: string;
  };

  export function getUrlPayloadExtras(): UrlPayloadExtras {
    const extras: UrlPayloadExtras = {};
    if (mediaUsername) extras.media_username = mediaUsername;
    if (mediaPassword) extras.media_password = mediaPassword;
    if (downloadVideoQuality !== downloadInitialVideoQuality)
      extras.video_quality = downloadVideoQuality;
    if (downloadAudioOnly !== downloadInitialAudioOnly) extras.audio_only = downloadAudioOnly;
    if (downloadAudioQuality !== downloadInitialAudioQuality)
      extras.audio_quality = downloadAudioQuality;
    return extras;
  }

  export function resetState() {
    mediaUrl = '';
    mediaUsername = '';
    mediaPassword = '';
    showDownloadOptions = false;
    downloadDefaults = null;
  }

  async function loadDownloadDefaults() {
    if (downloadDefaults) return;
    try {
      const [settings, defaults] = await Promise.all([
        getDownloadSettings(),
        getDownloadSystemDefaults(),
      ]);
      downloadDefaults = defaults;
      downloadVideoQuality = settings.video_quality;
      downloadAudioOnly = settings.audio_only;
      downloadAudioQuality = settings.audio_quality;
      downloadInitialVideoQuality = settings.video_quality;
      downloadInitialAudioOnly = settings.audio_only;
      downloadInitialAudioQuality = settings.audio_quality;
    } catch (err) {
      console.error('Failed to load download defaults:', err);
    }
  }

  async function pasteFromClipboard() {
    try {
      if (!navigator.clipboard?.readText) {
        toastStore.info($t('uploader.useCtrlV'));
        return;
      }
      if (!window.isSecureContext) {
        toastStore.info($t('uploader.clipboardRequiresHttps'));
        return;
      }
      const text = await navigator.clipboard.readText();
      if (text && text.trim()) {
        mediaUrl = text.trim();
        dispatch('urlChange', { url: mediaUrl });
        toastStore.success($t('uploader.pastedFromClipboard'));
      } else {
        toastStore.info($t('uploader.clipboardEmpty'));
      }
    } catch (error: unknown) {
      if ((error as Error).name !== 'NotAllowedError') {
        toastStore.info($t('uploader.useCtrlV'));
      }
    }
  }
</script>

<div class="url-panel">
  {#if !$isOnline}
    <div class="offline-banner">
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
        <circle cx="12" cy="12" r="10"></circle>
        <line x1="15" y1="9" x2="9" y2="15"></line>
        <line x1="9" y1="9" x2="15" y2="15"></line>
      </svg>
      <div>
        <strong>{$t('uploader.noInternet')}</strong><br />
        {$t('uploader.mediaNeedsInternet')}
      </div>
    </div>
  {/if}

  <div class="url-input-section">
    <label for="media-url" class="url-label">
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
        <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path>
        <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path>
      </svg>
      {$t('uploader.mediaUrl')}
    </label>
    <!-- dir=ltr on the wrapper too: the input is ltr (URLs), so its end padding and the absolutely placed paste button must resolve to the same side (R2). -->
    <div class="url-input-wrapper" dir="ltr">
      <input
        dir="ltr"
        id="media-url"
        type="url"
        placeholder={$t('uploader.mediaUrlPlaceholder')}
        class="url-input"
        bind:value={mediaUrl}
        on:input={() => dispatch('urlChange', { url: mediaUrl })}
        disabled={processingUrl || !$isOnline}
      />
      <button
        type="button"
        class="paste-button"
        on:click={pasteFromClipboard}
        disabled={processingUrl || !$isOnline}
        title={$t('uploader.pasteTooltip')}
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
          <rect width="8" height="4" x="8" y="2" rx="1" ry="1" />
          <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2" />
          <path d="M12 11h4" />
          <path d="M12 16h4" />
          <path d="M8 11h.01" />
          <path d="M8 16h.01" />
        </svg>
      </button>
    </div>

    {#if showProtectedMediaAuth}
      <div class="protected-media-auth">
        <div class="protected-media-header">{$t('uploader.protectedMediaCredentialsTitle')}</div>
        <div class="protected-media-fields">
          <div class="protected-media-field">
            <label for="media-username">{$t('uploader.protectedMediaUsernameLabel')}</label>
            <input
              id="media-username"
              type="text"
              class="protected-input"
              bind:value={mediaUsername}
              autocomplete="username"
              disabled={processingUrl || !$isOnline}
            />
          </div>
          <div class="protected-media-field">
            <label for="media-password">{$t('uploader.protectedMediaPasswordLabel')}</label>
            <input
              dir="ltr"
              id="media-password"
              type="password"
              class="protected-input"
              bind:value={mediaPassword}
              autocomplete="current-password"
              disabled={processingUrl || !$isOnline}
            />
          </div>
        </div>
        <p class="protected-media-hint">{$t('uploader.protectedMediaHint')}</p>
      </div>
    {/if}

    <!-- Download Quality Options -->
    <details
      class="download-options"
      bind:open={showDownloadOptions}
      on:toggle={() => {
        if (showDownloadOptions && !downloadDefaults) void loadDownloadDefaults();
      }}
    >
      <summary class="download-options-summary">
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
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
          <polyline points="7 10 12 15 17 10" />
          <line x1="12" y1="15" x2="12" y2="3" />
        </svg>
        {$t('uploader.downloadOptions')}
      </summary>
      {#if downloadDefaults}
        <div class="download-options-content">
          <div class="download-option-row">
            <label for="dl-video-quality">{$t('settings.download.videoQuality')}</label>
            <select
              id="dl-video-quality"
              bind:value={downloadVideoQuality}
              disabled={downloadAudioOnly}
              class="download-select"
            >
              {#each Object.entries(downloadDefaults.available_video_qualities) as [value, label] (value)}
                <option {value}>{videoQualityLabel($t, value, label)}</option>
              {/each}
            </select>
          </div>
          <div class="download-option-row">
            <label for="dl-audio-only">{$t('settings.download.audioOnly')}</label>
            <label class="download-toggle">
              <input id="dl-audio-only" type="checkbox" bind:checked={downloadAudioOnly} />
              <span class="download-toggle-slider"></span>
            </label>
          </div>
          {#if downloadAudioOnly}
            <div class="download-option-row">
              <label for="dl-audio-quality">{$t('settings.download.audioQuality')}</label>
              <select
                id="dl-audio-quality"
                bind:value={downloadAudioQuality}
                class="download-select"
              >
                {#each Object.entries(downloadDefaults.available_audio_qualities) as [value, label] (value)}
                  <option {value}>{audioQualityLabel($t, value, label)}</option>
                {/each}
              </select>
            </div>
          {/if}
          <p class="download-options-hint">{$t('uploader.downloadOptionsHint')}</p>
        </div>
      {:else}
        <div class="download-options-loading">
          <Spinner size="small" />
          {$t('common.loading')}
        </div>
      {/if}
    </details>
  </div>

  <div class="url-info-footer">
    <p class="url-platforms-note">{$t('uploader.urlPlatformsNote')}</p>
    <p class="url-terms-notice">
      <svg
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
        <circle cx="12" cy="12" r="10"></circle>
        <path d="M12 16v-4"></path>
        <path d="M12 8h.01"></path>
      </svg>
      <span>
        {$t('uploader.urlTermsNotice')}
        {#if termsAvailable}
          <button type="button" class="url-terms-link" on:click={() => (termsOpen = true)}>
            {$t('uploader.urlTermsLink')}
          </button>
        {/if}
      </span>
    </p>
  </div>
</div>

<LegalDocumentViewer isOpen={termsOpen} docKey={TERMS_KEY} onClose={() => (termsOpen = false)} />

<style>
  .url-panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .offline-banner {
    display: flex;
    align-items: flex-start;
    gap: var(--space-3);
    padding: var(--space-3);
    background: rgba(var(--error-color-rgb), 0.08);
    border: 1px solid rgba(var(--error-color-rgb), 0.2);
    border-radius: var(--radius-lg);
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }

  .offline-banner svg {
    flex-shrink: 0;
    color: var(--error-text);
    margin-top: var(--space-0-5);
  }

  .url-input-section {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .url-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-body);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .url-label svg {
    color: #ff0000;
  }

  .url-input-wrapper {
    position: relative;
    display: flex;
    align-items: center;
  }

  .url-input {
    width: 100%;
    padding-block: var(--space-2-5);
    padding-inline: var(--space-3) var(--space-10);
    font-size: var(--font-size-body);
  }
  .url-input:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .paste-button {
    position: absolute;
    inset-inline-end: 8px;
    background: transparent;
    border: none;
    color: var(--text-secondary);
    cursor: pointer;
    padding: var(--space-1-5);
    border-radius: var(--radius-sm);
    display: flex;
    align-items: center;
    transition: all var(--duration-fast) ease;
    z-index: var(--z-base);
  }

  .paste-button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .paste-button:hover:not(:disabled) {
    background: var(--button-hover);
    color: var(--primary-on-surface);
  }
  /* Protected Media Auth */
  .protected-media-auth {
    border: 1px dashed var(--border-color);
    border-radius: var(--radius-lg);
    padding: var(--space-3);
    background-color: var(--surface-color);
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .protected-media-header {
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .protected-media-fields {
    --protected-field-min: 140px;
    gap: var(--space-2) var(--space-4);
    grid-template-columns: repeat(auto-fit, minmax(var(--protected-field-min), 1fr));
    display: grid;
  }

  .protected-media-field {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }
  .protected-media-field label {
    font-size: var(--font-size-xs);
    color: var(--text-secondary);
  }

  .protected-input {
    width: 100%;
    padding: var(--space-1-5) var(--space-2);
    font-size: var(--font-size-sm);
  }

  .protected-input:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }
  .protected-media-hint {
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    margin: 0;
  }

  /* Download Options */
  .download-options {
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    overflow: hidden;
  }

  .download-options-summary {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    font-size: var(--font-size-sm);
    font-weight: var(--font-weight-medium);
    color: var(--text-secondary);
    cursor: pointer;
    list-style: none;
    transition: background var(--duration-fast) ease;
  }

  .download-options-summary::-webkit-details-marker {
    display: none;
  }
  .download-options-summary:hover {
    background: var(--surface-color);
  }

  .download-options-content {
    padding: var(--space-3);
    border-top: 1px solid var(--border-color);
    display: flex;
    flex-direction: column;
    gap: var(--space-2-5);
  }

  .download-option-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
  }

  .download-option-row label {
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }

  .download-select {
    padding: var(--space-1-5) var(--space-2);
    font-size: var(--font-size-sm);
    min-width: 120px;
  }

  .download-select:disabled {
    opacity: 0.5;
  }

  .download-toggle {
    position: relative;
    display: inline-block;
    width: 36px;
    height: 20px;
    cursor: pointer;
  }
  .download-toggle input {
    opacity: 0;
    width: 0;
    height: 0;
  }

  .download-toggle-slider {
    position: absolute;
    inset: 0;
    background-color: var(--border-color);
    border-radius: var(--radius-pill);
    transition: background var(--duration-base) ease;
  }

  .download-toggle-slider::before {
    content: '';
    position: absolute;
    width: 16px;
    height: 16px;
    inset-inline-start: 2px;
    bottom: 2px;
    background: var(--text-on-solid);
    border-radius: var(--radius-round);
    transition: transform var(--duration-base) ease;
  }

  .download-toggle input:checked + .download-toggle-slider {
    background-color: var(--primary-color);
  }
  .download-toggle input:checked + .download-toggle-slider::before {
    transform: translateX(16px);
  }
  :global([dir='rtl']) .download-toggle input:checked + .download-toggle-slider::before {
    transform: translateX(-16px);
  }

  .download-options-hint {
    font-size: var(--font-size-2xs);
    color: var(--text-secondary);
    margin: 0;
  }
  .download-options-loading {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-3);
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  /* URL Info Footer */
  .url-info-footer {
    display: flex;
    flex-direction: column;
    gap: var(--space-1-5);
    padding: var(--space-2-5);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-lg);
    background-color: var(--surface-color);
  }

  .url-platforms-note {
    margin: 0;
    font-size: var(--font-size-2xs);
    line-height: 1.5;
    color: var(--text-secondary);
    text-align: center;
  }

  .url-terms-notice {
    display: flex;
    align-items: baseline;
    gap: var(--space-1-5);
    margin: 0;
    font-size: var(--font-size-2xs);
    line-height: 1.4;
    color: var(--text-tertiary);
  }

  .url-terms-link {
    padding: 0;
    border: none;
    background: none;
    color: var(--primary-on-surface);
    font: inherit;
    text-decoration: underline;
    cursor: pointer;
  }

  .url-terms-notice svg {
    flex-shrink: 0;
    position: relative;
    top: 1px;
  }
</style>
