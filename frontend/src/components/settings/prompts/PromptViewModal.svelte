<script lang="ts">
  import BaseModal from '$components/ui/BaseModal.svelte';
  import { t } from '$stores/locale';
  import type { SummaryPrompt } from '$lib/api/prompts';
  import PromptCopyButton from '$components/settings/PromptCopyButton.svelte';
  import PromptCollectionTag from './PromptCollectionTag.svelte';

  export let prompt: SummaryPrompt | null;
  export let onClose: () => void;
</script>

<BaseModal isOpen={!!prompt} title={prompt?.name ?? ''} {onClose} size="lg">
  {#if prompt}
    <div class="prompt-details">
      <div class="detail-row">
        <strong>{$t('prompts.type')}</strong>
        {prompt.content_type || $t('prompts.contentTypeGeneral')}
      </div>
      {#if prompt.description}
        <div class="detail-row">
          <strong>{$t('common.description')}:</strong>
          {prompt.description}
        </div>
      {/if}
      <div class="detail-row">
        <strong>{$t('prompts.systemPrompt')}</strong>
        {prompt.is_system_default ? $t('common.yes') : $t('common.no')}
      </div>
      {#if prompt.linked_collections && prompt.linked_collections.length > 0}
        <div class="detail-row">
          <strong>{$t('prompts.usedByCollections')}:</strong>
          <div class="linked-collections-modal">
            {#each prompt.linked_collections as col (col.uuid)}
              <PromptCollectionTag name={col.name} />
            {/each}
          </div>
        </div>
      {/if}
    </div>
    <div class="prompt-text-container">
      <div class="prompt-text-header">
        <strong>{$t('prompts.promptTextLabel')}:</strong>
        <PromptCopyButton text={prompt.prompt_text} />
      </div>
      <div class="prompt-text-display">{prompt.prompt_text}</div>
    </div>
  {/if}
</BaseModal>

<style>
  .linked-collections-modal {
    display: inline-flex;
    flex-wrap: wrap;
    gap: var(--space-1-5);
    margin-top: var(--space-1);
  }

  .prompt-text-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: var(--space-3);
  }

  .prompt-details {
    margin-bottom: var(--space-6);
  }

  .detail-row {
    margin-bottom: var(--space-3);
    font-size: var(--settings-help-size);
  }

  .detail-row strong {
    color: var(--primary-on-surface);
    margin-inline-end: var(--space-2);
  }

  .prompt-text-container {
    margin-top: var(--space-6);
  }

  .prompt-text-container strong {
    display: block;
    margin-bottom: var(--space-3);
    color: var(--primary-on-surface);
  }

  .prompt-text-display {
    font-family: Monaco, Menlo, 'Ubuntu Mono', monospace;
    font-size: var(--settings-help-size);
    line-height: 1.6;
    color: var(--text-color);
    white-space: pre-wrap;
    overflow-wrap: break-word;
    background-color: var(--surface-color);
    padding: var(--space-4);
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
    max-height: 400px;
    overflow-y: auto;
  }
</style>
