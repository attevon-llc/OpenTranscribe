<script lang="ts">
  /**
   * The API key input of an LLM configuration. The key is WRITE-ONLY once saved: the server
   * never returns it, so editing a configuration that has one shows a "saved" state and a
   * "Replace key" button instead of a pre-filled field. Saving with the field untouched keeps
   * the stored key (the parent omits a blank `value` from the payload).
   */
  import FormField from '$components/ui/FormField.svelte';
  import EyeIcon from '$components/ui/EyeIcon.svelte';
  import { t } from '$stores/app/locale';

  export let value = '';
  /** The configuration being edited already stores a key. */
  export let hasStoredKey = false;
  export let disabled = false;
  export let required = false;

  let replacing = false;
  let showKey = false;

  $: keepingStored = hasStoredKey && !replacing;

  function keepStored() {
    value = '';
    replacing = false;
    showKey = false;
  }
</script>

{#if keepingStored}
  <div class="form-group">
    <span class="form-label" id="api-key-label">{$t('llm.apiKey')}</span>
    <div class="api-key-saved-row">
      <span class="api-key-saved" data-testid="api-key-saved" role="status">
        {$t('llm.apiKeySaved')}
      </span>
      <button
        type="button"
        class="btn btn-secondary"
        {disabled}
        on:click={() => (replacing = true)}
      >
        {$t('llm.replaceApiKey')}
      </button>
    </div>
  </div>
{:else}
  <FormField id="api-key" label={$t('llm.apiKey')} {required} labelSize="base">
    <svelte:fragment slot="label-after">
      <button
        type="button"
        class="settings-toggle-password"
        on:click={() => (showKey = !showKey)}
        aria-label={showKey ? $t('llm.hideApiKey') : $t('llm.showApiKey')}
      >
        <EyeIcon visible={showKey} />
      </button>
    </svelte:fragment>
    <input
      dir="ltr"
      type={showKey ? 'text' : 'password'}
      id="api-key"
      bind:value
      {disabled}
      class="form-control"
      placeholder={$t('llm.apiKeyPlaceholder')}
      autocomplete="off"
      {required}
    />
    {#if hasStoredKey}
      <button type="button" class="btn btn-secondary keep-stored" {disabled} on:click={keepStored}>
        {$t('llm.keepSavedApiKey')}
      </button>
    {/if}
  </FormField>
{/if}

<style>
  .api-key-saved-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3);
  }

  .api-key-saved {
    display: inline-block;
    padding: var(--space-0-5) var(--space-2);
    border: 1px solid var(--success-color);
    border-radius: var(--radius-pill);
    color: var(--text-color);
    background: var(--surface-color);
    font-size: var(--font-size-sm);
  }

  .keep-stored {
    margin-top: var(--space-2);
  }
</style>
