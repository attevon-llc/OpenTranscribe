<script lang="ts">
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { onMount } from 'svelte';
  import type { SummaryPrompt } from '$lib/api/prompts';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import { userPromptsOf, visibleSystemPrompts } from '$lib/settings/promptList';
  import {
    blankPromptForm,
    cloneForm,
    isPromptFormDirty,
    isPromptFormValid,
    promptFormFrom,
    type PromptFormData,
  } from '$lib/settings/promptForm';
  import PromptFormModal from './prompts/PromptFormModal.svelte';
  import PromptViewModal from './prompts/PromptViewModal.svelte';
  import PromptListSections from './promptSettings/PromptListSections.svelte';
  import { createPromptsController } from './promptSettings/promptsState';

  export let onSettingsChange: (() => void) | null = null;

  // Delete and unsaved-changes confirmations
  const confirmDialog = createConfirmDialog();
  const {
    isOpen: confirmOpen,
    title: confirmTitle,
    message: confirmMessage,
    confirmText: confirmLabel,
    cancelText: confirmCancelLabel,
    variant: confirmVariant,
  } = confirmDialog;

  // Lists, active prompt and every request that changes them
  const prompts = createPromptsController(confirmDialog, onSettingsChange);

  // Create/Edit prompt form
  let showCreateForm = false;
  let editingPrompt: SummaryPrompt | null = null;

  // The prompt open in the view modal, or null.
  let viewingPrompt: SummaryPrompt | null = null;

  // Form dirty state tracking
  let originalFormData: PromptFormData = blankPromptForm();
  let isDirty = false;

  let formData: PromptFormData = blankPromptForm();

  $: contentTypes = [
    { value: 'general', label: $t('prompts.contentTypeGeneral') },
    { value: 'meeting', label: $t('prompts.contentTypeMeeting') },
    { value: 'standup', label: $t('prompts.contentTypeStandup') },
    { value: 'one_on_one', label: $t('prompts.contentTypeOneOnOne') },
    { value: 'interview', label: $t('prompts.contentTypeInterview') },
    { value: 'podcast', label: $t('prompts.contentTypePodcast') },
    { value: 'documentary', label: $t('prompts.contentTypeDocumentary') },
    { value: 'qa_panel', label: $t('prompts.contentTypeQaPanel') },
    { value: 'speaker_identification', label: $t('prompts.contentTypeSpeakerIdentification') },
  ];

  onMount(async () => {
    await prompts.load();
  });

  function openCreateForm() {
    showCreateForm = true;
    editingPrompt = null;
    formData = blankPromptForm();
    originalFormData = cloneForm(formData);
  }

  function openEditForm(prompt: SummaryPrompt) {
    if (prompt.is_system_default) {
      toastStore.error($t('prompts.editSystemError'));
      return;
    }

    showCreateForm = true;
    editingPrompt = prompt;
    formData = promptFormFrom(prompt);
    originalFormData = cloneForm(formData);
  }

  function closeForm(force: boolean = false) {
    if (!force && isDirty) {
      confirmDialog.request(
        $t('prompts.unsavedChanges'),
        $t('prompts.unsavedChangesMessage'),
        executeCloseForm,
        {
          confirmText: $t('prompts.discardChanges'),
          cancelText: $t('prompts.keepEditing'),
          variant: 'warning',
        }
      );
      return;
    }

    executeCloseForm();
  }

  function executeCloseForm() {
    showCreateForm = false;
    editingPrompt = null;
    formData = blankPromptForm();
    originalFormData = cloneForm(formData);
  }

  async function savePrompt() {
    // Force close after a successful save (no dirty check needed).
    if (await prompts.save(editingPrompt, formData)) closeForm(true);
  }

  // Separate prompts by type - exclude speaker_identification from UI
  $: systemPrompts = visibleSystemPrompts($prompts.allPrompts);
  $: userPrompts = userPromptsOf($prompts.allPrompts);

  $: isFormValid = isPromptFormValid(formData);

  // Track form changes for dirty state (tags is an array, so JSON compare works)
  $: isDirty = isPromptFormDirty(formData, originalFormData);
</script>

<div class="prompt-settings provider-panel">
  {#if $prompts.loading}
    <SettingsSkeleton variant="form" count={3} label={$t('prompts.loading')} />
  {:else}
    <PromptListSections
      {systemPrompts}
      {userPrompts}
      sharedPrompts={$prompts.sharedPrompts}
      selectedPromptId={$prompts.selectedPromptId}
      saving={$prompts.saving}
      {contentTypes}
      onActivate={prompts.setActive}
      onView={(prompt) => (viewingPrompt = prompt)}
      onCreate={openCreateForm}
      onEdit={openEditForm}
      onDelete={prompts.confirmDelete}
      onShareToggle={prompts.toggleShare}
      onClone={prompts.clone}
    />
  {/if}

  <PromptFormModal
    isOpen={showCreateForm}
    {editingPrompt}
    bind:formData
    saving={$prompts.saving}
    {isDirty}
    {isFormValid}
    {contentTypes}
    onSubmit={savePrompt}
    onClose={() => closeForm()}
  />

  <PromptViewModal prompt={viewingPrompt} onClose={() => (viewingPrompt = null)} />

  <!-- Delete and unsaved-changes confirmations -->
  <ConfirmationModal
    bind:isOpen={$confirmOpen}
    title={$confirmTitle}
    message={$confirmMessage}
    confirmText={$confirmLabel}
    cancelText={$confirmCancelLabel}
    variant={$confirmVariant}
    on:confirm={confirmDialog.confirm}
    on:cancel={confirmDialog.cancel}
    on:close={confirmDialog.cancel}
  />
</div>

<style>
  .prompt-settings {
    max-width: 800px;
  }
</style>
