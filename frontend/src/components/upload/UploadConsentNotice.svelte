<!--
  UploadConsentNotice.svelte — the consent notice shown with the "speakers agreed" statement when the
  deployment requires upload consent.

  The server names which notice applies (`upload_notice_key` of the caller's consent summary) and
  serves its text, version and hash. This shows the title, the version and the text (expandable) and
  binds the (key, version, sha256) of what was shown, which the upload sends back: if the text changed
  before the upload started the server refuses it (409 `consent_notice_outdated`), so nothing is ever
  recorded against words the person did not see. Renders nothing when consent is not required or
  the notice cannot be read.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import { PrivacyApi, type NoticeOut } from '$lib/api/privacy';
  import type { ConsentNoticeRef } from '$lib/services/upload/types';
  import { t } from '$stores/app/locale';

  /** What the upload sends as `voiceprint_consent_notice`; null while none applies. */
  export let notice: ConsentNoticeRef | null = null;

  let shown: NoticeOut | null = null;

  // Fire-and-forget by design: every failure is caught and logged below, and the notice simply
  // does not render, so there is nothing for a caller to await.
  async function loadNotice(): Promise<void> {
    try {
      const summary = await PrivacyApi.getMyConsent();
      if (!summary.upload_consent_required) return;
      const notices = await PrivacyApi.listNotices();
      const found = notices.find((n) => n.key === summary.upload_notice_key);
      if (!found) return;
      shown = found;
      notice = {
        key: found.key as ConsentNoticeRef['key'],
        version: found.version,
        sha256: found.sha256,
      };
    } catch (error) {
      console.error('Failed to load the upload consent notice:', error);
    }
  }

  onMount(() => {
    void loadNotice();
  });
</script>

{#if shown}
  <div class="notice" data-testid="upload-consent-notice">
    <strong>{shown.title}</strong>
    <span class="meta">{$t('privacyData.notices.version', { version: shown.version })}</span>
    <details>
      <summary>{$t('privacyData.notices.viewText')}</summary>
      <pre dir="auto">{shown.markdown}</pre>
    </details>
  </div>
{/if}

<style>
  .notice {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    padding: var(--space-2-5) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--surface-color);
    font-size: var(--font-size-sm);
    color: var(--text-color);
  }

  .meta {
    color: var(--text-secondary);
  }

  pre {
    white-space: pre-wrap;
    margin: var(--space-2) 0 0;
    max-height: 14rem;
    overflow: auto;
    font-family: inherit;
    font-size: var(--font-size-sm);
  }
</style>
