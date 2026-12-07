<script lang="ts">
  /**
   * Step 5 of the connection stepper: review and save (plan section 9.2).
   *
   * Shows what will be saved, where text sent through it goes (from the catalog's hint; the
   * saved connection's badge is then the server's classification) and whether it was tested.
   * Saving without a passing test is allowed and says what that means (Open WebUI saves
   * untested; here the state stays visible on the card).
   */
  import Banner from '$components/ui/Banner.svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import { t } from '$stores/locale';
  import { llmProviderDisplayName, type ProviderDefaults } from '$lib/api/llmSettings';
  import { catalogEgress } from '$lib/settings/llmCatalog';
  import type { LLMFormData } from '$lib/settings/llmConfigForm';

  export let provider: ProviderDefaults;
  export let form: LLMFormData;
  /** The current settings passed a test. */
  export let tested = false;
  export let disabled = false;
  export let error = '';

  $: local = catalogEgress(provider) === 'local';
</script>

<div class="save-step">
  <dl class="summary">
    <div>
      <dt>{$t('llm.connections.connect.name')}</dt>
      <dd dir="auto">{form.name}</dd>
    </div>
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

  <p class="where">
    {local ? $t('llm.connections.egress.localNote') : $t('llm.connections.egress.remoteNote')}
  </p>

  {#if tested}
    <Banner tone="success" spaced={false}>{$t('llm.connections.save.tested')}</Banner>
  {:else}
    <Banner tone="warning" spaced={false}>{$t('llm.connections.save.untested')}</Banner>
  {/if}

  <div class="share">
    <Toggle
      id="llm-share-toggle"
      checked={form.is_shared}
      onchange={(v) => (form = { ...form, is_shared: v })}
      {disabled}
    />
    <label for="llm-share-toggle">{$t('settings.llmProvider.shareGlobally')}</label>
  </div>

  {#if error}
    <Banner tone="error" spaced={false} testid="llm-save-error">{error}</Banner>
  {/if}
</div>

<style>
  .save-step {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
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

  .where {
    margin: 0;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
  }

  .share {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    font-size: var(--font-size-sm);
  }
</style>
