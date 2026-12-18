<script lang="ts">
  /**
   * Replace a saved connection's API key (plan section 9.3): the key is write-only, so rotating
   * it is "type a new one". Saving stores the key and then runs the connection test against it,
   * so the user learns at once whether the new key works; a failed test leaves the dialog open
   * with the reason, and the new key stays saved (the card shows the failed test).
   */
  import { createEventDispatcher } from 'svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import { t } from '$stores/app/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    LLMSettingsApi,
    type ConnectionTestResponse,
    type UserLLMSettings,
  } from '$lib/api/llmSettings';
  import { testFailureFromError } from '$lib/settings/llmTestOutcome';
  import LLMApiKeyField from '$components/settings/LLMApiKeyField.svelte';
  import LLMTestResult from './LLMTestResult.svelte';

  export let config: UserLLMSettings | null = null;

  const dispatch = createEventDispatcher<{ replaced: UserLLMSettings; close: void }>();

  let key = '';
  let working = false;
  let saved = false;
  let error = '';
  let result: ConnectionTestResponse | null = null;
  let networkError = false;

  $: open = config !== null;
  // A fresh dialog for each connection it opens on.
  let openedFor: string | null = null;
  function resetFor(uuid: string | null) {
    if (uuid === openedFor) return;
    openedFor = uuid;
    key = '';
    working = false;
    saved = false;
    error = '';
    result = null;
    networkError = false;
  }
  $: resetFor(config?.uuid ?? null);

  async function replace() {
    if (!config || !key.trim() || working) return;
    working = true;
    error = '';
    result = null;
    networkError = false;
    try {
      const updated = await LLMSettingsApi.updateSettings(config.uuid, { api_key: key.trim() });
      saved = true;
      key = '';
      dispatch('replaced', updated);
      try {
        result = await LLMSettingsApi.testConfiguration(config.uuid);
      } catch (err: unknown) {
        const failure = testFailureFromError(err);
        networkError = failure.network;
        result = failure.network ? null : failure.result;
      }
    } catch (err: unknown) {
      error = getErrorMessage(err, $t('llm.configSaveFailed'));
    } finally {
      working = false;
    }
  }
</script>

<BaseModal
  isOpen={open}
  size="sm"
  title={$t('llm.connections.replaceKey.title', { name: config?.name ?? '' })}
  onClose={() => dispatch('close')}
>
  <form class="replace" on:submit|preventDefault={replace}>
    <p class="help">{$t('llm.connections.replaceKey.help')}</p>
    <LLMApiKeyField bind:value={key} hasStoredKey={false} disabled={working} required />
    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}
    {#if saved}
      <p class="done" data-testid="llm-key-replaced">{$t('llm.connections.replaceKey.saved')}</p>
      <LLMTestResult running={working} {result} {networkError} model={config?.model_name ?? ''} />
    {/if}
  </form>

  <svelte:fragment slot="footer">
    <button type="button" class="btn btn-secondary" on:click={() => dispatch('close')}>
      {saved ? $t('llm.connections.saved.done') : $t('common.cancel')}
    </button>
    {#if !saved}
      <button
        type="button"
        class="btn btn-primary"
        on:click={replace}
        disabled={working || !key.trim()}
      >
        {#if working}<Spinner size="small" />{/if}
        {$t('llm.connections.replaceKey.submit')}
      </button>
    {/if}
  </svelte:fragment>
</BaseModal>

<style>
  .replace {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .help {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  .error {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--error-text);
  }

  .done {
    margin: 0;
    font-size: var(--settings-help-size);
    color: var(--text-color);
  }
</style>
