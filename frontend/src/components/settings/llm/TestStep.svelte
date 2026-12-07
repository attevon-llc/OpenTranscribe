<script lang="ts">
  /**
   * Step 4 of the connection stepper: test the connection (plan section 9.2).
   *
   * The test is explicit, never automatic (it makes a real, if tiny, request to the provider).
   * The result is a localized sentence for the server's failure class, in a live region. The
   * step can be skipped: the user can still save, and the connection will be marked "Not tested".
   */
  import { createEventDispatcher } from 'svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { t } from '$stores/locale';
  import { llmProviderDisplayName, type ConnectionTestResponse } from '$lib/api/llmSettings';
  import type { LLMFormData } from '$lib/settings/llmConfigForm';
  import LLMTestResult from './LLMTestResult.svelte';

  export let form: LLMFormData;
  export let canTest = false;
  export let running = false;
  export let result: ConnectionTestResponse | null = null;
  export let networkError = false;
  export let stale = false;

  const dispatch = createEventDispatcher<{ run: void }>();

  $: ran = result !== null || networkError;
</script>

<div class="test-step">
  <p class="intro">{$t('llm.connections.test.intro')}</p>

  <dl class="summary">
    <div>
      <dt>{$t('llm.connections.save.provider')}</dt>
      <dd>{llmProviderDisplayName(form.provider, $t)}</dd>
    </div>
    <div>
      <dt>{$t('llm.connections.save.model')}</dt>
      <dd dir="ltr">{form.model_name}</dd>
    </div>
    {#if form.base_url}
      <div>
        <dt>{$t('llm.baseUrl')}</dt>
        <dd dir="ltr">{form.base_url}</dd>
      </div>
    {/if}
  </dl>

  <div class="actions">
    <button
      type="button"
      class="btn btn-primary"
      on:click={() => dispatch('run')}
      disabled={running || !canTest}
    >
      {#if running}
        <Spinner size="small" />
        {$t('llm.testing')}
      {:else if ran}
        {$t('llm.connections.test.runAgain')}
      {:else}
        {$t('llm.testConnection')}
      {/if}
    </button>
  </div>

  <LLMTestResult {running} {result} {networkError} {stale} model={form.model_name} />

  {#if !ran && !running}
    <p class="skip">{$t('llm.connections.test.skipHint')}</p>
  {/if}
</div>

<style>
  .test-step {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .intro,
  .skip {
    margin: 0;
    font-size: var(--font-size-md);
    color: var(--text-secondary);
  }

  .summary {
    display: grid;
    gap: var(--space-2);
    margin: 0;
    padding: var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-background);
  }

  .summary div {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  dt {
    min-width: 7rem;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  dd {
    margin: 0;
    font-size: var(--font-size-sm);
    overflow-wrap: anywhere;
  }
</style>
