<!--
  PresetDiffDialog.svelte — what applying a preset would change, shown before it is applied.

  The server computed the diff and a digest of it; applying sends that digest back, so the preset
  is applied only if nothing moved since this preview (409 `preset_diff_changed` otherwise). A key
  the deployment cannot write (`skipped`) and a value the preset only recommends (`recommendations`:
  deleting recordings or chats is the operator's decision) are listed, never written.
-->
<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import type { PresetOut } from '$lib/api/privacy';
  import { t } from '$stores/app/locale';

  export let isOpen = false;
  export let preset: PresetOut | null = null;
  export let presetLabel = '';
  export let busy = false;
  export let errorKey = '';
  export let onClose: () => void = () => {};
  export let onApply: () => void = () => {};

  const show = (value: unknown) =>
    value === null || value === undefined
      ? '-'
      : typeof value === 'boolean'
        ? value
          ? $t('privacyData.on')
          : $t('privacyData.off')
        : String(value);
</script>

<BaseModal
  {isOpen}
  {onClose}
  size="lg"
  title={$t('privacyData.preset.diffTitle', { name: presetLabel })}
>
  {#if preset}
    <div class="diff" data-testid="preset-diff">
      {#if preset.diff.length === 0}
        <p>{$t('privacyData.preset.nothingToChange')}</p>
      {:else}
        <p>{$t('privacyData.preset.diffIntro', { count: preset.diff.length })}</p>
        <table>
          <thead>
            <tr>
              <th scope="col">{$t('privacyData.preset.colSetting')}</th>
              <th scope="col">{$t('privacyData.preset.colNow')}</th>
              <th scope="col">{$t('privacyData.preset.colAfter')}</th>
            </tr>
          </thead>
          <tbody>
            {#each preset.diff as row (row.key)}
              <tr>
                <td><code dir="ltr">{row.key}</code></td>
                <td dir="auto">{show(row.current)}</td>
                <td dir="auto"><strong>{show(row.preset)}</strong></td>
              </tr>
            {/each}
          </tbody>
        </table>
      {/if}

      {#if preset.skipped.length > 0}
        <h5>{$t('privacyData.preset.skippedTitle')}</h5>
        <ul data-testid="preset-skipped">
          {#each preset.skipped as row (row.key)}
            <li><code dir="ltr">{row.key}</code>: <span dir="auto">{row.reason}</span></li>
          {/each}
        </ul>
      {/if}

      {#if preset.recommendations.length > 0}
        <h5>{$t('privacyData.preset.recommendationsTitle')}</h5>
        <p class="note">{$t('privacyData.preset.recommendationsNote')}</p>
        <ul data-testid="preset-recommendations">
          {#each preset.recommendations as row (row.key)}
            <li><code dir="ltr">{row.key}</code>: {show(row.value)}</li>
          {/each}
        </ul>
      {/if}

      {#if errorKey}
        <p class="error" role="alert">{$t(errorKey)}</p>
      {/if}
    </div>
  {/if}

  <svelte:fragment slot="footer">
    <button class="btn btn-secondary" type="button" on:click={onClose}>
      {$t('common.cancel')}
    </button>
    <button
      class="btn btn-primary"
      type="button"
      data-testid="preset-apply"
      disabled={busy || !preset || preset.diff.length === 0}
      on:click={onApply}
    >
      {busy ? $t('privacyData.preset.applying') : $t('privacyData.preset.apply')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .diff {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    font-size: var(--font-size-md);
    color: var(--text-color);
  }

  p,
  h5,
  ul {
    margin: 0;
  }

  h5 {
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-semibold);
  }

  ul {
    padding-inline-start: var(--space-5);
    line-height: 1.5;
  }

  table {
    width: 100%;
    border-collapse: collapse;
  }

  th,
  td {
    padding: var(--space-1-5) var(--space-2);
    text-align: start;
    border-bottom: 1px solid var(--border-color);
    vertical-align: top;
  }

  th {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  code {
    font-size: var(--font-size-sm);
    background: var(--surface-secondary);
    border-radius: var(--radius-sm);
    padding: 0 var(--space-1);
    overflow-wrap: anywhere;
  }

  .note {
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .error {
    color: var(--error-text);
  }
</style>
