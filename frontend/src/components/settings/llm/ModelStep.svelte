<script lang="ts">
  /**
   * Step 3 of the connection stepper: choose the model (plan section 9.2).
   *
   * Models are listed from the provider's own endpoint when the catalog says it can
   * (`discovery`), once automatically when the step opens with what it needs, and again on
   * request. The catalog's default model is already in the field, and the field is ALWAYS
   * editable (the list can fail, or be huge, as OpenRouter's is). The list is a radio group
   * with a filter box; a failure reads inline, in a live region, never as a toast. The context
   * window and temperature sit under "Advanced" with the existing explanation that the window
   * bounds how much transcript the chat can send.
   */
  import { onMount } from 'svelte';
  import FormField from '$components/ui/FormField.svelte';
  import ExpandableSection from '$components/ui/ExpandableSection.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { t } from '$stores/app/locale';
  import type { ProviderDefaults, UserLLMSettings } from '$lib/api/llmSettings';
  import { connectFields } from '$lib/settings/llmCatalog';
  import type { LLMFormData } from '$lib/settings/llmConfigForm';
  import {
    canListModels,
    listModels,
    type DiscoveredModel,
    type ModelListRequest,
  } from '$lib/settings/llmModels';

  export let provider: ProviderDefaults;
  export let form: LLMFormData;
  export let editing: UserLLMSettings | null = null;
  export let disabled = false;

  /** Most rows drawn at once; a longer list is narrowed with the filter. */
  const MAX_ROWS = 100;

  let models: DiscoveredModel[] | null = null;
  let loading = false;
  let failure: { kind: 'network' | 'refused'; message: string } | null = null;
  let filter = '';
  let advancedOpen = false;

  $: request = {
    baseUrl: form.base_url,
    apiKey: form.api_key,
    editing: editing ? { uuid: editing.uuid, hasApiKey: Boolean(editing.has_api_key) } : null,
  } satisfies ModelListRequest;
  $: canList = canListModels(provider, request);
  $: listable = provider.discovery !== 'none';
  $: needle = filter.trim().toLowerCase();
  $: matches = (models ?? []).filter(
    (m) => !needle || `${m.id} ${m.detail}`.toLowerCase().includes(needle)
  );
  $: shown = matches.slice(0, MAX_ROWS);

  async function load() {
    loading = true;
    failure = null;
    const result = await listModels(provider, request);
    loading = false;
    if (result.ok) models = result.models;
    else failure = { kind: result.kind, message: result.message };
  }

  onMount(() => {
    if (listable && canList) void load();
  });

  function pick(id: string) {
    form = { ...form, model_name: id };
  }
</script>

<div class="model-step form-stack">
  <FormField
    id="model-name"
    label={$t('llm.connections.model.name')}
    hint={connectFields(provider).aws
      ? $t('llm.bedrock.modelHelp')
      : $t('llm.connections.model.manualHelp')}
    required
    labelSize="base"
    let:describedby
  >
    <input
      type="text"
      id="model-name"
      aria-describedby={describedby}
      bind:value={form.model_name}
      {disabled}
      class="form-control"
      dir="ltr"
      autocomplete="off"
      placeholder={provider.default_model || $t('llm.modelNamePlaceholder')}
      list={provider.suggested_models.length > 0 ? 'llm-model-suggestions' : undefined}
      required
    />
    {#if provider.suggested_models.length > 0}
      <datalist id="llm-model-suggestions">
        {#each provider.suggested_models as suggestion (suggestion)}
          <option value={suggestion}></option>
        {/each}
      </datalist>
    {/if}
  </FormField>

  {#if listable}
    <section class="list" aria-labelledby="llm-model-list-heading">
      <div class="list-header">
        <h4 id="llm-model-list-heading">{$t('llm.connections.model.available')}</h4>
        <button
          type="button"
          class="btn btn-secondary btn-sm"
          on:click={load}
          disabled={loading || disabled || !canList}
          title={canList ? undefined : $t('llm.connections.model.needsConnection')}
        >
          {#if loading}<Spinner size="small" />{/if}
          {models ? $t('llm.connections.model.refresh') : $t('llm.connections.model.fetch')}
        </button>
      </div>

      <div class="status" role="status" aria-live="polite">
        {#if loading}
          {$t('llm.connections.model.fetching')}
        {:else if failure}
          <span class="error" data-testid="llm-model-error">
            {failure.kind === 'network'
              ? $t('llm.connections.test.networkError')
              : $t('llm.modelsLoadFailed')}
            {$t('llm.connections.model.typeInstead')}
          </span>
          {#if failure.message}
            <details class="details">
              <summary>{$t('llm.connections.test.details')}</summary>
              <p dir="auto">{failure.message}</p>
            </details>
          {/if}
        {:else if models && models.length === 0}
          {$t('llm.connections.model.none')}
        {:else if models}
          {$t('llm.connections.model.count', { total: models.length })}
        {/if}
      </div>

      {#if models && models.length > 0}
        <div class="filter">
          <label for="llm-model-filter">{$t('llm.connections.model.filter')}</label>
          <input
            id="llm-model-filter"
            dir="ltr"
            type="search"
            class="form-control"
            autocomplete="off"
            bind:value={filter}
          />
        </div>
        <fieldset class="rows">
          <legend class="sr-only">{$t('llm.connections.model.available')}</legend>
          {#each shown as model (model.id)}
            <label class="row" class:selected={form.model_name === model.id}>
              <input
                type="radio"
                name="llm-model"
                value={model.id}
                checked={form.model_name === model.id}
                on:change={() => pick(model.id)}
              />
              <span class="id" dir="ltr">{model.id}</span>
              {#if model.detail}<span class="detail" dir="auto">{model.detail}</span>{/if}
            </label>
          {/each}
        </fieldset>
        {#if matches.length > shown.length}
          <p class="more">{$t('llm.connections.model.truncated', { shown: shown.length })}</p>
        {/if}
      {/if}
    </section>
  {/if}

  <ExpandableSection title={$t('llm.connections.model.advanced')} bind:expanded={advancedOpen}>
    <div class="advanced form-stack">
      <FormField
        id="max-tokens"
        label={$t('llm.maxTokens')}
        hint={$t('llm.maxTokensHelp')}
        labelSize="base"
        let:describedby
      >
        <input
          type="number"
          id="max-tokens"
          aria-describedby={describedby}
          bind:value={form.max_tokens}
          {disabled}
          class="form-control"
          min="512"
          max="2000000"
        />
      </FormField>
      <FormField id="temperature" label={$t('llm.temperature')} labelSize="base">
        <input
          type="text"
          id="temperature"
          bind:value={form.temperature}
          {disabled}
          class="form-control"
          placeholder="0.3"
          inputmode="decimal"
        />
      </FormField>
    </div>
  </ExpandableSection>
</div>

<style>
  .model-step {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .list-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
  }

  .list-header h4 {
    margin: 0;
    font-size: var(--settings-text-size);
  }

  .status {
    min-height: var(--space-6);
    margin-top: var(--space-2);
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .error {
    color: var(--error-text);
  }

  .details {
    margin-top: var(--space-1);
    font-size: var(--settings-help-size);
  }

  .details p {
    margin: var(--space-1) 0 0;
    overflow-wrap: anywhere;
  }

  .filter {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    margin-bottom: var(--space-2);
    font-size: var(--settings-help-size);
  }

  .rows {
    display: flex;
    flex-direction: column;
    max-height: 16rem;
    margin: 0;
    padding: 0;
    overflow-y: auto;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .row {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    padding: var(--space-2) var(--space-3);
    cursor: pointer;
  }

  .row:hover,
  .row:focus-within {
    background: var(--hover-color);
  }

  .row.selected {
    background: rgba(var(--primary-color-rgb), 0.08);
  }

  .id {
    font-family: var(--font-mono);
    font-size: var(--settings-help-size);
    overflow-wrap: anywhere;
  }

  .detail {
    margin-inline-start: auto;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .more {
    margin: var(--space-1) 0 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .advanced {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    padding-top: var(--space-3);
  }
</style>
