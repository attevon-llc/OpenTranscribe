<script lang="ts">
  /**
   * The user's AI connections (plan sections 9.3 and 9.8): their own, then those shared with
   * them, or an empty state that says what a connection is for and that transcription works
   * without one. Cards raise events; the panel that owns the data answers them.
   */
  import { createEventDispatcher } from 'svelte';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import { t } from '$stores/app/locale';
  import type { UserLLMSettings } from '$lib/api/llmSettings';
  import LLMConnectionCard from './LLMConnectionCard.svelte';

  export let connections: UserLLMSettings[] = [];
  export let shared: UserLLMSettings[] = [];
  export let defaultId: string | null = null;
  export let busy = false;
  /** uuid of the connection whose test is running. */
  export let testingUuid: string | null = null;
  export let probingReasoning: string | null = null;
  export let probingWindow: string | null = null;

  const dispatch = createEventDispatcher<{ add: void; deleteall: void }>();

  $: probing = probingReasoning !== null || probingWindow !== null;
  $: testBlocked = testingUuid !== null;
  $: isEmpty = connections.length === 0 && shared.length === 0;
</script>

<section class="saved-configs-section" aria-labelledby="llm-connections-heading">
  <div class="section-header">
    <h4 id="llm-connections-heading">{$t('llm.connections.list.title')}</h4>
    {#if !isEmpty}
      <button
        type="button"
        class="btn btn-primary create-config-button"
        on:click={() => dispatch('add')}
      >
        <MenuIcon name="plus" size={16} />
        {$t('llm.connections.list.add')}
      </button>
    {/if}
  </div>

  {#if connections.length > 0}
    <ul class="config-list" aria-label={$t('llm.connections.list.title')}>
      {#each connections as config (config.uuid)}
        <LLMConnectionCard
          {config}
          isDefault={config.uuid === defaultId}
          {busy}
          {probing}
          testing={testingUuid === config.uuid}
          {testBlocked}
          probingReasoning={probingReasoning === config.uuid}
          on:setdefault
          on:test
          on:edit
          on:replacekey
          on:share
          on:reasoning
          on:contextwindow
          on:toggleenabled
          on:delete
        />
      {/each}
    </ul>

    <div class="delete-all-section">
      <button
        type="button"
        class="btn btn-danger delete-all-button"
        on:click={() => dispatch('deleteall')}
        disabled={busy}
        title={$t('settings.llmProvider.deleteAllTooltip')}
      >
        <MenuIcon name="trash" size={16} />
        {$t('settings.llmProvider.deleteAllConfigs')}
      </button>
    </div>
  {/if}

  {#if shared.length > 0}
    <h4 class="shared-heading">{$t('settings.llmProvider.sharedByOthers')}</h4>
    <ul class="config-list" aria-label={$t('settings.llmProvider.sharedByOthers')}>
      {#each shared as config (config.uuid)}
        <LLMConnectionCard
          {config}
          isDefault={config.uuid === defaultId}
          {busy}
          {probing}
          testing={testingUuid === config.uuid}
          {testBlocked}
          on:setdefault
          on:test
        />
      {/each}
    </ul>
  {/if}

  {#if isEmpty}
    <EmptyState
      bordered
      icon="globe"
      titleSize="xl"
      padding="var(--space-12) clamp(var(--space-4), 5vw, var(--space-8))"
      title={$t('llm.connections.empty.title')}
      description={$t('llm.connections.empty.body')}
    >
      <button
        type="button"
        class="btn btn-primary create-first-config-btn"
        on:click={() => dispatch('add')}
      >
        <MenuIcon name="plus" size={16} />
        {$t('llm.connections.empty.add')}
      </button>
    </EmptyState>
  {/if}
</section>

<style>
  .section-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3);
    margin-bottom: var(--space-4);
  }

  .section-header h4,
  .shared-heading {
    margin: 0;
    font-size: var(--settings-card-title-size);
  }

  .shared-heading {
    margin-top: var(--space-8);
    margin-bottom: var(--space-4);
  }

  .config-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .delete-all-section {
    margin-top: var(--space-8);
    padding-top: var(--space-4);
    border-top: 1px solid var(--border-color);
    text-align: center;
  }

  @media (max-width: 768px) {
    .section-header {
      flex-wrap: wrap;
    }

    .create-config-button,
    .create-first-config-btn,
    .delete-all-button {
      width: 100%;
      justify-content: center;
      min-height: 44px;
    }
  }
</style>
