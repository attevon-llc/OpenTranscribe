<script lang="ts">
  import type { SummaryPrompt } from '$lib/api/prompts';
  import { t } from '$stores/locale';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import PromptCardList from '$components/settings/prompts/PromptCardList.svelte';
  import PromptSectionHeader from '$components/settings/promptSettings/PromptSectionHeader.svelte';

  export let systemPrompts: SummaryPrompt[];
  export let userPrompts: SummaryPrompt[];
  export let sharedPrompts: SummaryPrompt[];
  export let selectedPromptId: string | null;
  export let saving: boolean;
  export let contentTypes: { value: string; label: string }[];
  export let onActivate: (promptId: string) => void;
  export let onView: (prompt: SummaryPrompt) => void;
  export let onCreate: () => void;
  export let onEdit: (prompt: SummaryPrompt) => void;
  export let onDelete: (prompt: SummaryPrompt) => void;
  export let onShareToggle: (prompt: SummaryPrompt) => void;
  export let onClone: (prompt: SummaryPrompt) => void;
</script>

<!-- System Prompts -->
{#if systemPrompts.length > 0}
  <div class="saved-configs-section">
    <PromptSectionHeader>
      <svelte:fragment slot="icon">
        <svg
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
        </svg>
      </svelte:fragment>
      <svelte:fragment slot="title">{$t('prompts.systemPrompts')}</svelte:fragment>
    </PromptSectionHeader>

    <PromptCardList
      variant="system"
      prompts={systemPrompts}
      {selectedPromptId}
      {saving}
      {contentTypes}
      {onActivate}
      {onView}
    />
  </div>
{/if}

<!-- Custom Prompts -->
<div class="saved-configs-section">
  <PromptSectionHeader>
    <svelte:fragment slot="icon">
      <svg
        width="16"
        height="16"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14,2 14,8 20,8" />
        <line x1="16" y1="13" x2="8" y2="13" />
        <line x1="16" y1="17" x2="8" y2="17" />
        <polyline points="10,9 9,9 8,9" />
      </svg>
    </svelte:fragment>
    <svelte:fragment slot="title">{$t('prompts.customPrompts')}</svelte:fragment>
    {#if userPrompts.length > 0 || sharedPrompts.length > 0}
      <button
        class="btn btn-primary create-config-button"
        on:click={onCreate}
        title={$t('prompts.createNew')}
      >
        <svg
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <line x1="12" y1="5" x2="12" y2="19" />
          <line x1="5" y1="12" x2="19" y2="12" />
        </svg>
        {$t('prompts.createPrompt')}
      </button>
    {/if}
  </PromptSectionHeader>

  {#if userPrompts.length > 0}
    <PromptCardList
      variant="own"
      prompts={userPrompts}
      {selectedPromptId}
      {saving}
      {contentTypes}
      {onActivate}
      {onView}
      {onEdit}
      {onDelete}
      {onShareToggle}
    />
  {:else}
    <EmptyState
      bordered
      titleSize="xl"
      padding="var(--space-12) var(--space-8)"
      title={$t('prompts.noCustomPrompts')}
      description={$t('prompts.noCustomPromptsDesc')}
    >
      <svg
        slot="icon"
        width="48"
        height="48"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="2"
        stroke-linecap="round"
        stroke-linejoin="round"
      >
        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
        <polyline points="14,2 14,8 20,8" />
        <line x1="16" y1="13" x2="8" y2="13" />
        <line x1="16" y1="17" x2="8" y2="17" />
        <polyline points="10,9 9,9 8,9" />
      </svg>
      <button class="btn btn-primary" on:click={onCreate}>
        <svg
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <line x1="12" y1="5" x2="12" y2="19" />
          <line x1="5" y1="12" x2="19" y2="12" />
        </svg>
        {$t('prompts.createFirstPrompt')}
      </button>
    </EmptyState>
  {/if}
</div>

<!-- Shared Prompts from Others -->
{#if sharedPrompts.length > 0}
  <div class="saved-configs-section">
    <PromptSectionHeader shared>
      <svelte:fragment slot="icon">
        <svg
          width="16"
          height="16"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <circle cx="12" cy="12" r="10" />
          <line x1="2" y1="12" x2="22" y2="12" />
          <path
            d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"
          />
        </svg>
      </svelte:fragment>
      <svelte:fragment slot="title">{$t('prompts.sharedByOthers')}</svelte:fragment>
    </PromptSectionHeader>

    <PromptCardList
      variant="shared"
      prompts={sharedPrompts}
      {selectedPromptId}
      {saving}
      {contentTypes}
      {onActivate}
      {onView}
      {onClone}
    />
  </div>
{/if}
