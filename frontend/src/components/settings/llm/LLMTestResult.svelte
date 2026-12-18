<script lang="ts">
  /**
   * The outcome of "Test connection", in one polite live region that exists before the result
   * does (a region added together with its text is not announced). Success says what answered;
   * a failure says the CLASS of failure in this locale's words and what to do, from the server's
   * `reason_code`. The server's English sentence is offered only as technical detail, never as
   * the message. A network failure (the OpenTranscribe server itself did not answer) is a
   * different state from a provider failure and says so.
   */
  import Spinner from '$components/ui/Spinner.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { t } from '$stores/app/locale';
  import type { ConnectionTestResponse } from '$lib/api/llmSettings';
  import { TEST_REASON_KEYS } from '$lib/i18n/llmConnectionKeys';

  export let running = false;
  export let result: ConnectionTestResponse | null = null;
  /** The OpenTranscribe server did not answer the test request at all. */
  export let networkError = false;
  /** The settings changed after this result was produced. */
  export let stale = false;
  /** The configured model, named in the success sentence. */
  export let model = '';

  $: reasonKey = result?.reason_code ? TEST_REASON_KEYS[result.reason_code] : null;
</script>

<div
  class="test-result"
  role="status"
  aria-live="polite"
  aria-atomic="true"
  data-testid="llm-test-result"
>
  {#if running}
    <p class="line"><Spinner size="small" /> {$t('llm.connections.test.running')}</p>
  {:else if networkError}
    <p class="line error">
      <MenuIcon name="status-error" size={16} />
      {$t('llm.connections.test.networkError')}
    </p>
  {:else if result && stale}
    <p class="line warning">
      <MenuIcon name="warning" size={16} />
      {$t('llm.connections.test.stale')}
    </p>
  {:else if result?.success}
    <p class="line success" data-state="success">
      <MenuIcon name="status-success" size={16} />
      {#if result.response_time_ms != null}
        {$t('llm.connections.test.success', { model, ms: result.response_time_ms })}
      {:else}
        {$t('llm.connections.test.successNoLatency', { model })}
      {/if}
    </p>
  {:else if result}
    <p class="line error" data-state="failed">
      <MenuIcon name="status-error" size={16} />
      {reasonKey ? $t(reasonKey) : $t('llm.connections.reason.unknown')}
    </p>
    {#if result.message}
      <details class="details">
        <summary>{$t('llm.connections.test.details')}</summary>
        <p dir="auto">{result.message}</p>
      </details>
    {/if}
  {/if}
</div>

<style>
  .test-result {
    min-height: var(--space-8);
  }

  .line {
    display: flex;
    align-items: flex-start;
    gap: var(--space-2);
    margin: 0;
    font-size: var(--settings-text-size);
    color: var(--text-color);
  }

  .success {
    color: var(--success-text);
  }

  .error {
    color: var(--error-text);
  }

  .warning {
    color: var(--warning-text);
  }

  .details {
    margin-top: var(--space-2);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .details p {
    margin: var(--space-1) 0 0;
    overflow-wrap: anywhere;
  }
</style>
