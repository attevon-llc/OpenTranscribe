<script lang="ts">
  import FormField from '$components/ui/FormField.svelte';
  import Toggle from '$components/ui/Toggle.svelte';
  import MenuIcon from '$components/ui/MenuIcon.svelte';
  import BaseModal from '$components/ui/BaseModal.svelte';
  import Spinner from '$components/ui/Spinner.svelte';
  import TagInput from '$components/ui/TagInput.svelte';
  import { t } from '$stores/locale';
  import type { SummaryPrompt } from '$lib/api/prompts';
  import type { PromptFormData } from '$lib/settings/promptForm';
  import PromptCopyButton from '$components/settings/PromptCopyButton.svelte';

  export let isOpen: boolean;
  /** The prompt being edited, or null for a new one. */
  export let editingPrompt: SummaryPrompt | null;
  export let formData: PromptFormData;
  export let saving: boolean;
  export let isDirty: boolean;
  export let isFormValid: boolean;
  export let contentTypes: { value: string; label: string }[];
  export let onSubmit: () => void;
  export let onClose: () => void;
</script>

<BaseModal {isOpen} {onClose} size="md">
  <svelte:fragment slot="header">
    <h2 class="modal-title">
      {editingPrompt ? $t('prompts.editExisting') : $t('prompts.createNew')}
    </h2>
    {#if isDirty}
      <span
        class="unsaved-dot"
        role="img"
        aria-label={$t('prompts.unsavedChanges')}
        title={$t('prompts.unsavedChanges')}
      >
        <MenuIcon name="dot" size={10} />
      </span>
    {/if}
  </svelte:fragment>
  <form id="prompt-form" on:submit|preventDefault={onSubmit} class="prompt-form">
    <FormField id="name" label={$t('prompts.promptName')}>
      <input
        type="text"
        id="name"
        bind:value={formData.name}
        disabled={saving}
        class="form-control"
        placeholder={$t('prompts.promptNamePlaceholder')}
        required
      />
    </FormField>

    <FormField id="content_type" label={$t('prompts.contentType')}>
      <select
        id="content_type"
        bind:value={formData.content_type}
        disabled={saving}
        class="form-control"
      >
        {#each contentTypes as type (type.value)}
          <option value={type.value}>{type.label}</option>
        {/each}
      </select>
    </FormField>

    <FormField id="description" label={$t('common.description')}>
      <input
        type="text"
        id="description"
        bind:value={formData.description}
        disabled={saving}
        class="form-control"
        placeholder={$t('prompts.descriptionPlaceholder')}
      />
    </FormField>

    <FormField id="tags" label={$t('prompts.tags')} hint={$t('prompts.tagsHelp')} let:describedby>
      <TagInput
        id="tags"
        {describedby}
        bind:tags={formData.tags}
        placeholder={$t('prompts.tagsPlaceholder')}
        disabled={saving}
      />
    </FormField>

    <!-- Share with all users -->
    <div class="provider-share-row">
      <div class="toggle-label">
        <Toggle
          id="promptsettings-toggle-1"
          checked={formData.is_shared}
          onchange={(v) => (formData.is_shared = v)}
          disabled={saving}
        />
        <label class="toggle-text" for="promptsettings-toggle-1">
          {$t('prompts.shareGlobally')}
        </label>
      </div>
    </div>

    <FormField
      id="prompt_text"
      label={$t('prompts.promptText')}
      labelSize="sm"
      hint={$t('prompts.promptTextHelp')}
      let:describedby
    >
      <svelte:fragment slot="label-after">
        {#if formData.prompt_text.trim()}
          <PromptCopyButton text={formData.prompt_text} />
        {/if}
      </svelte:fragment>
      <textarea
        id="prompt_text"
        aria-describedby={describedby}
        bind:value={formData.prompt_text}
        disabled={saving}
        class="form-control textarea"
        rows="8"
        placeholder={$t('prompts.promptTextPlaceholder')}
        required></textarea>
      <div class="llm-hint">
        <strong>
          <svg
            xmlns="http://www.w3.org/2000/svg"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
            stroke-linejoin="round"
            class="tip-icon"
          >
            <circle cx="12" cy="12" r="5"></circle>
            <line x1="12" y1="1" x2="12" y2="3"></line>
            <line x1="12" y1="21" x2="12" y2="23"></line>
            <line x1="4.22" y1="4.22" x2="5.64" y2="5.64"></line>
            <line x1="18.36" y1="18.36" x2="19.78" y2="19.78"></line>
            <line x1="1" y1="12" x2="3" y2="12"></line>
            <line x1="21" y1="12" x2="23" y2="12"></line>
            <line x1="4.22" y1="19.78" x2="5.64" y2="18.36"></line>
            <line x1="18.36" y1="5.64" x2="19.78" y2="4.22"></line>
          </svg>
          {$t('prompts.llmTip')}
        </strong>
        {$t('prompts.llmTipText')}
      </div>
    </FormField>
  </form>
  <svelte:fragment slot="footer">
    <button type="button" class="btn btn-secondary" on:click={onClose} disabled={saving}>
      {$t('prompts.cancel')}
    </button>
    <button
      type="submit"
      form="prompt-form"
      class="btn btn-primary"
      disabled={saving || !isFormValid}
    >
      {#if saving}<Spinner size="small" color="white" />{/if}
      {editingPrompt ? $t('prompts.updatePrompt') : $t('prompts.createPromptBtn')}
    </button>
  </svelte:fragment>
</BaseModal>

<style>
  .prompt-form {
    padding: var(--space-6);
    display: flex;
    flex-direction: column;
    gap: var(--space-5);
  }

  label {
    font-weight: var(--font-weight-medium);
    font-size: var(--settings-help-size);
    color: var(--text-color);
  }

  .form-control {
    padding: var(--space-3);
    font-size: var(--settings-help-size);
  }

  .form-control.textarea {
    resize: vertical;
    font-family: Monaco, Menlo, 'Ubuntu Mono', monospace;
    font-size: var(--settings-help-size);
    line-height: 1.5;
  }

  .form-control:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  /* LLM Hint Styling */
  .llm-hint {
    margin-top: var(--space-3);
    padding: var(--space-3);
    background: var(--color-info-bg);
    border: 1px solid var(--color-info-border);
    color: var(--text-color);
    border-radius: var(--radius-md);
    font-size: var(--settings-help-size);
    line-height: 1.3;
  }

  .llm-hint strong {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    margin-bottom: var(--space-1);
    color: var(--info-text);
  }

  .tip-icon {
    flex-shrink: 0;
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

  .modal-title {
    margin: 0;
    font-size: var(--font-size-xl);
    font-weight: var(--font-weight-semibold);
    color: var(--text-color);
  }

  .unsaved-dot {
    display: inline-flex;
    align-items: center;
    color: var(--warning-text);
    flex-shrink: 0;
  }

  button:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }
</style>
