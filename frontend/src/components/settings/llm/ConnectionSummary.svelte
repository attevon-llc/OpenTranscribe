<script lang="ts">
  /** The review list shared by the test and save steps: what is about to be tested or saved. */
  import { t } from '$stores/app/locale';
  import { llmProviderDisplayName } from '$lib/api/llmSettings';
  import type { LLMFormData } from '$lib/settings/llmConfigForm';

  export let form: LLMFormData;
  export let showName = false;
</script>

<dl class="summary">
  {#if showName}
    <div>
      <dt>{$t('llm.connections.connect.name')}</dt>
      <dd dir="auto">{form.name}</dd>
    </div>
  {/if}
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

<style>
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
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  dd {
    margin: 0;
    font-size: var(--settings-help-size);
    overflow-wrap: anywhere;
  }
</style>
