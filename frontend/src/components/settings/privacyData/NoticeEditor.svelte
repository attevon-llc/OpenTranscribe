<!--
  NoticeEditor.svelte — the consent notices in force, and the operator's own text for each.

  Each notice is a versioned, hashed text: a consent is recorded against its (key, version, sha256),
  so changing the text needs a NEW version (409 `version_exists` otherwise) and older consents then
  show "notice outdated". The shipped texts are templates, not legal advice. The text is shown as
  plain text, never as HTML.
-->
<script lang="ts">
  import { onMount } from 'svelte';
  import SettingsCard from '$components/settings/transcription/SettingsCard.svelte';
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import Badge from '$components/ui/Badge.svelte';
  import { PrivacyApi, type NoticeOut } from '$lib/api/privacy';
  import { privacyDataErrorKey } from '$lib/settings/privacyDataErrors';
  import { t } from '$stores/app/locale';
  import { toastStore } from '$stores/app/toast';

  let notices: NoticeOut[] = [];
  let loading = true;
  let loadFailed = false;
  let editingKey: string | null = null;
  let version = '';
  let markdown = '';
  let busy = false;
  let errorKey = '';

  async function load() {
    loading = true;
    loadFailed = false;
    try {
      notices = await PrivacyApi.listNotices();
    } catch (error) {
      console.error('Failed to load the consent notices:', error);
      loadFailed = true;
    } finally {
      loading = false;
    }
  }

  function edit(notice: NoticeOut) {
    editingKey = notice.key;
    version = '';
    markdown = notice.markdown;
    errorKey = '';
  }

  async function save(key: string) {
    if (busy) return;
    busy = true;
    errorKey = '';
    try {
      const saved = await PrivacyApi.setNotice(key, version.trim(), markdown);
      notices = notices.map((n) => (n.key === key ? saved : n));
      editingKey = null;
      toastStore.success($t('privacyData.notices.saved'));
    } catch (error) {
      console.error('Failed to save the consent notice:', error);
      errorKey = privacyDataErrorKey(error, 'privacyData.error.saveFailed');
    } finally {
      busy = false;
    }
  }

  async function useBuiltIn(key: string) {
    if (busy) return;
    busy = true;
    try {
      await PrivacyApi.clearNotice(key);
      await load();
      toastStore.success($t('privacyData.notices.restored'));
    } catch (error) {
      console.error('Failed to restore the built-in notice:', error);
      toastStore.error($t(privacyDataErrorKey(error, 'privacyData.error.saveFailed')));
    } finally {
      busy = false;
    }
  }

  onMount(() => {
    void load();
  });
</script>

<SettingsCard title={$t('privacyData.notices.title')} description={$t('privacyData.notices.intro')}>
  {#if loading}
    <SettingsSkeleton variant="rows" count={3} label={$t('common.loading')} />
  {:else if loadFailed}
    <p class="error" role="alert">{$t('privacyData.notices.loadError')}</p>
    <button type="button" class="btn btn-secondary" on:click={load}>{$t('common.retry')}</button>
  {:else}
    <div class="list" data-testid="notice-list">
      {#each notices as notice (notice.key)}
        <div class="notice" data-testid="notice-{notice.key}">
          <div class="head">
            <h5>{notice.title}</h5>
            <Badge variant={notice.source === 'operator' ? 'info' : 'default'}>
              {notice.source === 'operator'
                ? $t('privacyData.notices.sourceOperator')
                : $t('privacyData.notices.sourceBuiltIn')}
            </Badge>
            <span class="meta">
              {$t('privacyData.notices.version', { version: notice.version })}
            </span>
            <code dir="ltr" title={notice.sha256}>{notice.sha256.slice(0, 12)}</code>
          </div>
          <p class="purpose" dir="auto">{notice.purpose}</p>

          {#if editingKey === notice.key}
            <form on:submit|preventDefault={() => save(notice.key)}>
              <label>
                <span>{$t('privacyData.notices.newVersion')}</span>
                <input type="text" maxlength="32" required bind:value={version} dir="ltr" />
              </label>
              <label>
                <span>{$t('privacyData.notices.text')}</span>
                <textarea rows="10" maxlength="20000" required bind:value={markdown} dir="auto"
                ></textarea>
              </label>
              {#if errorKey}
                <p class="error" role="alert">{$t(errorKey)}</p>
              {/if}
              <div class="actions">
                <button class="btn btn-primary" type="submit" disabled={busy || !version.trim()}>
                  {$t('common.save')}
                </button>
                <button
                  class="btn btn-secondary"
                  type="button"
                  on:click={() => (editingKey = null)}
                >
                  {$t('common.cancel')}
                </button>
              </div>
            </form>
          {:else}
            <details>
              <summary>{$t('privacyData.notices.viewText')}</summary>
              <pre dir="auto">{notice.markdown}</pre>
            </details>
            <div class="actions">
              <button class="btn btn-secondary btn-sm" type="button" on:click={() => edit(notice)}>
                {$t('privacyData.notices.edit')}
              </button>
              {#if notice.source === 'operator'}
                <button
                  class="btn btn-secondary btn-sm"
                  type="button"
                  disabled={busy}
                  on:click={() => useBuiltIn(notice.key)}
                >
                  {$t('privacyData.notices.useBuiltIn')}
                </button>
              {/if}
            </div>
          {/if}
        </div>
      {/each}
    </div>
  {/if}
</SettingsCard>

<style>
  .list {
    display: flex;
    flex-direction: column;
    gap: var(--settings-stack-gap);
  }

  .notice {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .head {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: center;
  }

  h5 {
    margin: 0;
    font-size: var(--settings-item-title-size);
    font-weight: var(--font-weight-semibold);
  }

  .meta,
  .purpose {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  code {
    font-size: var(--font-size-xs);
    background: var(--surface-secondary);
    border-radius: var(--radius-sm);
    padding: 0 var(--space-1);
  }

  pre {
    white-space: pre-wrap;
    margin: var(--space-2) 0 0;
    padding: var(--space-3);
    max-height: 20rem;
    overflow: auto;
    font-family: inherit;
    font-size: var(--settings-text-size);
    background: var(--surface-secondary);
    border-radius: var(--radius-md);
  }

  form {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  label {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--settings-label-size);
    font-weight: var(--font-weight-medium);
  }

  input {
    max-width: 12rem;
  }

  textarea {
    width: 100%;
    resize: vertical;
  }

  .actions {
    display: flex;
    gap: var(--space-2);
  }

  .error {
    margin: 0;
    color: var(--error-text);
  }
</style>
