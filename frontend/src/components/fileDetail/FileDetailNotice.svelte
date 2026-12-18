<script lang="ts">
  import { resolve } from '$app/paths';
  import { t } from '$stores/locale';

  /** `error`: the load failed (retry, or back to the gallery when nothing can help); `missing`: no file. */
  export let kind: 'error' | 'missing' = 'error';
  export let message = '';
  /** 404/403: the file is missing or not visible to this user; retrying can't help. */
  export let notFound = false;
  export let onRetry: () => void = () => {};
</script>

{#if kind === 'missing'}
  <div class="no-file-container">
    <p>{message}</p>
  </div>
{:else}
  <div class="error-container">
    <p class="error-message">{message}</p>
    {#if notFound}
      <a href={resolve('/')} class="back-to-gallery-link">{$t('nav.backToGallery')}</a>
    {:else}
      <button on:click={() => onRetry()} title={$t('fileDetail.retryTooltip')}>
        {$t('fileDetail.tryAgain')}
      </button>
    {/if}
  </div>
{/if}

<style>
  .error-container,
  .no-file-container {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-height: 50vh;
    text-align: center;
  }

  .error-message {
    color: var(--error-text);
    margin-bottom: var(--space-4);
  }

  .error-container button {
    background: var(--primary-color);
    color: var(--text-on-solid);
    border: none;
    padding: var(--space-2-5) var(--space-5);
    border-radius: var(--radius-md);
    cursor: pointer;
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
  }

  .error-container button:hover {
    background: var(--primary-hover);
  }

  .back-to-gallery-link {
    color: var(--primary-on-surface);
    font-size: var(--font-size-md);
    font-weight: var(--font-weight-medium);
    text-decoration: none;
  }

  .back-to-gallery-link:hover {
    text-decoration: underline;
  }
</style>
