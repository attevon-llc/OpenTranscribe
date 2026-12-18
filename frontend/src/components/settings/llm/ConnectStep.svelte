<script lang="ts">
  /**
   * Step 2 of the connection stepper: how to reach the provider (plan section 9.2).
   *
   * Which fields appear is read from the catalog entry (`connectFields`): an API key (required,
   * optional or none), the Amazon Bedrock account fields, an editable base URL, and any
   * non-secret options the provider asks for (`options`, with the server-named label and help
   * keys). Provider notes (`note_keys`) render here, before the user commits a secret.
   * Secrets are write-only: an edit shows "API key saved" and a Replace key button, never the key.
   */
  import FormField from '$components/ui/FormField.svelte';
  import Banner from '$components/ui/Banner.svelte';
  import { t } from '$stores/app/locale';
  import type { ProviderDefaults, UserLLMSettings } from '$lib/api/llmSettings';
  import { connectFields } from '$lib/settings/llmCatalog';
  import type { LLMFormData } from '$lib/settings/llmConfigForm';
  import LLMApiKeyField from '$components/settings/LLMApiKeyField.svelte';
  import LLMBedrockFields from '$components/settings/LLMBedrockFields.svelte';

  export let provider: ProviderDefaults;
  export let form: LLMFormData;
  export let editing: UserLLMSettings | null = null;
  export let isAdmin = false;
  export let disabled = false;

  $: fields = connectFields(provider);
  $: showKey = fields.apiKey !== 'none' || Boolean(editing?.has_api_key);
  $: localUrl = provider.base_url_hint === 'local';

  function setOption(name: string, value: string) {
    form = { ...form, provider_options: { ...form.provider_options, [name]: value } };
  }
</script>

<div class="connect form-stack">
  {#each provider.note_keys as key (key)}
    <Banner tone="info" live="off" spaced={false}>{$t(key)}</Banner>
  {/each}

  <FormField
    id="config-name"
    label={$t('llm.connections.connect.name')}
    hint={$t('llm.connections.connect.nameHelp')}
    required
    labelSize="base"
    let:describedby
  >
    <input
      type="text"
      id="config-name"
      aria-describedby={describedby}
      bind:value={form.name}
      {disabled}
      class="form-control"
      placeholder={$t('llm.configNamePlaceholder')}
      autocomplete="off"
      required
    />
  </FormField>

  {#if fields.baseUrl}
    <FormField
      id="base-url"
      label={$t('llm.baseUrl')}
      hint={localUrl ? $t('llm.baseUrlTooltipLocal') : $t('llm.connections.connect.baseUrlCloud')}
      required
      labelSize="base"
      let:describedby
    >
      <input
        dir="ltr"
        type="url"
        id="base-url"
        aria-describedby={describedby}
        bind:value={form.base_url}
        {disabled}
        class="form-control"
        placeholder={provider.default_base_url || 'https://api.example.com/v1'}
        autocomplete="off"
        required
      />
    </FormField>
  {/if}

  {#if fields.aws}
    <LLMBedrockFields
      bind:region={form.aws_region}
      bind:accessKeyId={form.aws_access_key_id}
      bind:secretAccessKey={form.aws_secret_access_key}
      bind:sessionToken={form.aws_session_token}
      bind:clearCredentials={form.clear_aws_credentials}
      hasSavedCredentials={Boolean(editing?.has_aws_credentials)}
      regions={provider.suggested_regions}
      {isAdmin}
      {disabled}
    />
  {/if}

  {#if showKey}
    <LLMApiKeyField
      bind:value={form.api_key}
      hasStoredKey={Boolean(editing?.has_api_key)}
      {disabled}
      required={fields.apiKey === 'required' && !editing}
    />
    {#if fields.apiKey === 'optional'}
      <p class="field-desc">{$t('llm.connections.connect.keyOptional')}</p>
    {/if}
  {/if}

  {#each fields.options as option (option.name)}
    <FormField
      id="option-{option.name}"
      label={$t(option.label_key)}
      hint={$t(option.help_key)}
      required={option.required}
      labelSize="base"
      let:describedby
    >
      <input
        dir="ltr"
        type="text"
        id="option-{option.name}"
        aria-describedby={describedby}
        value={form.provider_options[option.name] ?? ''}
        on:input={(e) => setOption(option.name, e.currentTarget.value)}
        {disabled}
        class="form-control"
        autocomplete="off"
        list={option.suggested?.length ? `option-${option.name}-suggestions` : undefined}
        required={option.required}
      />
      {#if option.suggested?.length}
        <datalist id="option-{option.name}-suggestions">
          {#each option.suggested as suggestion (suggestion)}
            <option value={suggestion}></option>
          {/each}
        </datalist>
      {/if}
    </FormField>
  {/each}
</div>

<style>
  .connect {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
  }

  .field-desc {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }
</style>
