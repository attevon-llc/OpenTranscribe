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
  import ConnectionSummary from './ConnectionSummary.svelte';
  import { t } from '$stores/app/locale';
  import type { ConnectionTestResponse } from '$lib/api/llmSettings';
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

  <ConnectionSummary {form} />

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
    font-size: var(--settings-text-size);
    color: var(--text-secondary);
  }
</style>
