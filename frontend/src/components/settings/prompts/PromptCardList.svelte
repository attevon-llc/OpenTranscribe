<script lang="ts">
  import Toggle from '$components/ui/Toggle.svelte';
  import ActivateIcon from '$components/ui/ActivateIcon.svelte';
  import { t } from '$stores/locale';
  import type { SummaryPrompt } from '$lib/api/prompts';
  import PromptLinkedCollections from './PromptLinkedCollections.svelte';
  import PromptTagPills from './PromptTagPills.svelte';

  /** Which of the three lists this is: built-in, the user's own, or shared by others. */
  export let variant: 'system' | 'own' | 'shared';
  export let prompts: SummaryPrompt[];
  export let selectedPromptId: string | null;
  export let saving: boolean;
  export let contentTypes: { value: string; label: string }[];
  export let onActivate: (uuid: string) => void;
  export let onView: (prompt: SummaryPrompt) => void;
  export let onEdit: (prompt: SummaryPrompt) => void = () => {};
  export let onDelete: (prompt: SummaryPrompt) => void = () => {};
  export let onClone: (prompt: SummaryPrompt) => void = () => {};
  export let onShareToggle: (prompt: SummaryPrompt) => void = () => {};

  // A prompt card shows its type by label; an unknown type keeps its code, an empty one is general.
  // `types` is passed in so the template re-renders when a language switch rebuilds `contentTypes`.
  function contentTypeLabel(
    code: string | null | undefined,
    types: { value: string; label: string }[]
  ): string {
    const value = code || 'general';
    return types.find((c) => c.value === value)?.label ?? value;
  }

  // Function to prevent native tooltip flicker and position tooltip
  function removeTitle(event: MouseEvent) {
    const target = event.target as Element | null;
    // Remove title attribute to prevent native tooltip
    if (target?.hasAttribute('title')) {
      target.removeAttribute('title');
    }
    // Check parent elements too
    const element = target?.closest('[title]');
    if (element) {
      element.removeAttribute('title');
    }

    // Position the tooltip dynamically
    const tooltip = target?.closest('.info-tooltip');
    if (!(tooltip instanceof HTMLElement)) return;
    const rect = tooltip.getBoundingClientRect();

    tooltip.style.setProperty('--tooltip-left', `${rect.left + rect.width / 2}px`);
    tooltip.style.setProperty('--tooltip-top', `${rect.bottom}px`);
  }
</script>

{#snippet activateControl(prompt: SummaryPrompt)}
  {#if selectedPromptId === prompt.uuid}
    <div class="config-status currently-active">
      <div class="status-indicator">
        <svg
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <polyline points="20,6 9,17 4,12" />
        </svg>
      </div>
      <span class="status-text">{$t('prompts.currentlyActive')}</span>
    </div>
  {:else}
    <button
      class="btn btn-success activate-button"
      on:click={() => onActivate(prompt.uuid)}
      disabled={saving}
      title={$t('prompts.makeActive')}
    >
      <ActivateIcon strokeLinecap="round" />
      {$t('prompts.activate')}
    </button>
  {/if}
{/snippet}

{#snippet viewButton(prompt: SummaryPrompt)}
  <button
    class="btn btn-secondary view-button"
    on:click={() => onView(prompt)}
    title={$t('prompts.viewPrompt')}
  >
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
    >
      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  </button>
{/snippet}

<div class="config-list">
  {#each prompts as prompt (prompt.uuid)}
    <div
      class="config-item"
      class:shared={variant === 'shared'}
      class:active={selectedPromptId === prompt.uuid}
    >
      <div class="config-info">
        <div class="config-name">
          {prompt.name}
          {#if variant === 'system'}
            <span
              class="info-tooltip"
              role="tooltip"
              data-tooltip={$t('prompts.systemPromptTooltip')}
              on:mouseenter={removeTitle}
            >
              <svg
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2"
                stroke-linecap="round"
                stroke-linejoin="round"
              >
                <circle cx="12" cy="12" r="10" />
                <path d="M12 16v-4" />
                <path d="M12 8h.01" />
              </svg>
            </span>
          {:else if variant === 'own'}
            {#if prompt.is_shared}<span class="share-badge">{$t('prompts.shared')}</span>{/if}
          {:else}
            <span class="share-badge">{$t('prompts.shared')}</span>
            {#if prompt.author_role === 'admin' || prompt.author_role === 'super_admin'}
              <span class="admin-badge">{$t('settings.sharing.adminBadge')}</span>
            {/if}
          {/if}
        </div>
        <div class="config-provider">
          {contentTypeLabel(prompt.content_type, contentTypes)}
        </div>
        {#if prompt.description}
          <div class="config-url">{prompt.description}</div>
        {/if}
        {#if variant !== 'system' && prompt.tags && prompt.tags.length > 0}
          <PromptTagPills tags={prompt.tags} />
        {/if}
        {#if variant !== 'shared' && prompt.linked_collections && prompt.linked_collections.length > 0}
          <PromptLinkedCollections collections={prompt.linked_collections} />
        {/if}
        {#if variant === 'own'}
          <div class="provider-share-row">
            <div class="toggle-label">
              <Toggle
                id="share-prompt-{prompt.uuid}"
                checked={!!prompt.is_shared}
                onchange={() => onShareToggle(prompt)}
                disabled={saving}
              />
              <label class="toggle-text" for="share-prompt-{prompt.uuid}">
                {$t('prompts.shareGlobally')}
              </label>
            </div>
          </div>
        {:else if variant === 'shared'}
          {#if prompt.author_name}
            <div class="shared-by">
              {$t('prompts.sharedBy', { name: prompt.author_name })}
            </div>
          {/if}
          {#if prompt.shared_by_name && prompt.shared_by_name !== prompt.author_name}
            <div class="shared-by">
              {$t('prompts.sharedByAttribution', { admin: prompt.shared_by_name })}
            </div>
          {/if}
        {/if}
      </div>
      <div class="prompt-actions">
        {@render activateControl(prompt)}

        {#if variant === 'shared'}
          <button
            class="btn btn-secondary clone-button"
            on:click={() => onClone(prompt)}
            disabled={saving}
            title={$t('prompts.clone')}
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
            </svg>
            {$t('prompts.clone')}
          </button>
        {/if}

        {@render viewButton(prompt)}
        {#if variant === 'own'}
          <button
            class="btn btn-secondary edit-button"
            on:click={() => onEdit(prompt)}
            disabled={saving}
            title={$t('prompts.editPrompt')}
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7" />
              <path d="m18.5 2.5 a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z" />
            </svg>
          </button>
          <button
            class="btn btn-danger-outline delete-config-button"
            on:click={() => onDelete(prompt)}
            disabled={saving}
            title={`Delete prompt: ${prompt.name}`}
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <polyline points="3,6 5,6 21,6" />
              <path
                d="m19,6v14a2,2 0 0,1 -2,2H7a2,2 0 0,1 -2,-2V6m3,0V4a2,2 0 0,1 2,-2h4a2,2 0 0,1 2,2v2"
              />
              <line x1="10" y1="11" x2="10" y2="17" />
              <line x1="14" y1="11" x2="14" y2="17" />
            </svg>
          </button>
        {/if}
      </div>
    </div>
  {/each}
</div>

<style>
  .prompt-actions {
    display: flex;
    gap: var(--space-2);
    flex-wrap: wrap;
    align-items: center;
  }

  .config-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--space-4);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--card-bg);
    transition: all var(--duration-base) ease;
  }

  .config-name {
    font-weight: var(--font-weight-medium);
    color: var(--text-color);
    font-size: var(--settings-help-size);
    margin-bottom: var(--space-1);
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .info-tooltip {
    display: inline-flex;
    align-items: center;
    color: var(--text-secondary);
    opacity: 0.6;
    cursor: help;
    transition: opacity var(--duration-base) ease;
    position: relative;
  }

  .info-tooltip:hover {
    opacity: 1;
    color: var(--primary-on-surface);
  }

  .info-tooltip[data-tooltip]:hover::after {
    content: attr(data-tooltip);
    position: fixed;
    left: var(--tooltip-left, 50%);
    top: var(--tooltip-top, 50%);
    background: var(--tooltip-bg);
    color: var(--tooltip-text);
    padding: var(--space-2) var(--space-3);
    border-radius: var(--radius-md);
    font-size: var(--settings-help-size);
    font-weight: normal;
    max-width: 320px;
    white-space: normal;
    z-index: var(--z-toast);
    line-height: 1.4;
    box-shadow: var(--shadow-lg);
    text-align: start;
    pointer-events: none;
    transform: translate(-50%, 8px);
  }

  .config-url {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    max-width: 400px;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    text-overflow: ellipsis;
    line-height: 1.4;
  }

  @media (max-width: 768px) {
    .prompt-actions {
      justify-content: flex-start;
    }

    .prompt-actions button {
      min-height: 44px;
    }
  }

  /* Shared config styles */
  .config-item.shared {
    border-inline-start: 3px solid var(--info-color);
    background: rgba(var(--accent-rgb), 0.04);
  }

  :global([data-theme='dark']) .config-item.shared {
    background: rgba(var(--info-color-rgb), 0.06);
  }

  .share-badge {
    display: inline-flex;
    align-items: center;
    padding: 1px var(--space-1-5);
    border-radius: var(--radius-xl);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-semibold);
    background: rgba(var(--accent-rgb), 0.12);
    color: var(--primary-on-surface);
    text-transform: uppercase;
    letter-spacing: 0.02em;
  }

  :global([data-theme='dark']) .share-badge {
    background: rgba(var(--info-color-rgb), 0.15);
  }

  .admin-badge {
    display: inline-flex;
    align-items: center;
    padding: 1px var(--space-1-5);
    border-radius: var(--radius-xl);
    font-size: var(--settings-badge-size);
    font-weight: var(--font-weight-semibold);
    background: rgba(var(--warning-color-rgb), 0.12);
    color: var(--warning-text);
    text-transform: uppercase;
    letter-spacing: 0.02em;
  }

  :global([data-theme='dark']) .admin-badge {
    background: rgba(var(--warning-color-rgb), 0.2);
  }

  .shared-by {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
    margin-top: var(--space-1-5);
    font-style: italic;
  }

  .toggle-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    cursor: pointer;
    font-weight: var(--font-weight-regular);
  }

  .toggle-text {
    font-size: var(--settings-help-size);
    color: var(--text-secondary);
  }

  button:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }
</style>
