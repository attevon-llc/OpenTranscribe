<script lang="ts">
  import SettingsSkeleton from '$components/ui/SettingsSkeleton.svelte';
  import { onMount } from 'svelte';
  import { PromptsApi, type SummaryPrompt } from '$lib/api/prompts';
  import ConfirmationModal from '$components/ui/ConfirmationModal.svelte';
  import { createConfirmDialog } from '$lib/ui/confirmDialog';
  import { toastStore } from '$stores/toast';
  import { t } from '$stores/locale';
  import { getErrorMessage } from '$lib/utils/apiError';
  import {
    activeAfterDelete,
    defaultPromptId,
    findPromptById,
    splitLoadedPrompts,
    userPromptsOf,
    visibleSystemPrompts,
  } from '$lib/settings/promptList';
  import {
    blankPromptForm,
    cloneForm,
    isPromptFormDirty,
    isPromptFormValid,
    promptFormFrom,
    type PromptFormData,
  } from '$lib/settings/promptForm';
  import { withShareState } from '$lib/settings/shareState';
  import EmptyState from '$components/ui/EmptyState.svelte';
  import PromptCardList from './prompts/PromptCardList.svelte';
  import PromptFormModal from './prompts/PromptFormModal.svelte';
  import PromptViewModal from './prompts/PromptViewModal.svelte';

  export let onSettingsChange: (() => void) | null = null;

  // State variables
  let loading = false;
  let saving = false;

  let allPrompts: SummaryPrompt[] = [];
  let activePrompt: SummaryPrompt | null = null;
  let selectedPromptId: string | null = null; // UUID

  // Create/Edit prompt form
  let showCreateForm = false;
  let editingPrompt: SummaryPrompt | null = null;

  // The prompt open in the view modal, or null.
  let viewingPrompt: SummaryPrompt | null = null;

  // Shared prompts
  let sharedPrompts: SummaryPrompt[] = [];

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
    await loadData();
  });

  async function loadData() {
    loading = true;

    try {
      // Load prompts and active prompt in parallel
      const [promptsResponse, activeResponse] = await Promise.all([
        PromptsApi.getAllPrompts({ include_system: true, include_user: true }),
        PromptsApi.getActivePrompt(),
      ]);

      // Separate own prompts from shared prompts (shared are non-owner, non-system)
      const split = splitLoadedPrompts(promptsResponse);
      allPrompts = split.own;
      sharedPrompts = split.shared;

      activePrompt = activeResponse.active_prompt;
      selectedPromptId = activeResponse.active_prompt_id;

      // Auto-select universal prompt if no prompt is selected
      if (!selectedPromptId && allPrompts.length > 0) {
        const fallbackId = defaultPromptId(allPrompts);
        if (fallbackId) await setActivePrompt(fallbackId);
      }
    } catch (err: unknown) {
      console.error('Error loading prompts:', err);
      toastStore.error(getErrorMessage(err, $t('prompts.loadFailed')));
    } finally {
      loading = false;
    }
  }

  async function setActivePrompt(promptId: string) {
    saving = true;

    try {
      await PromptsApi.setActivePrompt({
        prompt_id: promptId,
      });

      selectedPromptId = promptId;
      activePrompt = findPromptById(promptId, allPrompts, sharedPrompts);
      toastStore.success($t('prompts.activePromptUpdated'));

      if (onSettingsChange) {
        onSettingsChange();
      }
    } catch (err: unknown) {
      console.error('Error setting active prompt:', err);
      const errorMessage = getErrorMessage(err, $t('prompts.setActiveFailed'));
      toastStore.error(errorMessage);
    } finally {
      saving = false;
    }
  }

  async function handleClone(prompt: SummaryPrompt) {
    saving = true;

    try {
      await PromptsApi.clonePrompt(prompt.uuid);
      await loadData();
      toastStore.success($t('prompts.cloneSuccess'));

      if (onSettingsChange) {
        onSettingsChange();
      }
    } catch (err: unknown) {
      console.error('Error cloning prompt:', err);
      const status = (err as { response?: { status?: number } })?.response?.status;
      const fallback = status === 400 ? $t('prompts.cloneLimitReached') : $t('prompts.cloneFailed');
      toastStore.error(getErrorMessage(err, fallback));
    } finally {
      saving = false;
    }
  }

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
    if (!formData.name.trim() || !formData.prompt_text.trim()) {
      toastStore.error($t('prompts.nameAndTextRequired'));
      return;
    }

    saving = true;

    try {
      if (editingPrompt) {
        // Update existing prompt
        const updatedPrompt = await PromptsApi.updatePrompt(editingPrompt.uuid, formData);

        // Update in the list
        const index = allPrompts.findIndex((p) => p.uuid === updatedPrompt.uuid);
        if (index >= 0) {
          allPrompts[index] = updatedPrompt;
          allPrompts = [...allPrompts]; // Trigger reactivity
        }

        toastStore.success($t('prompts.promptUpdated'));
      } else {
        // Create new prompt
        const newPrompt = await PromptsApi.createPrompt(formData);

        allPrompts = [...allPrompts, newPrompt];
        toastStore.success($t('prompts.promptCreated'));
      }

      // Force close after successful save (no dirty check needed)
      closeForm(true);

      if (onSettingsChange) {
        onSettingsChange();
      }
    } catch (err: unknown) {
      console.error('Error saving prompt:', err);
      toastStore.error(getErrorMessage(err, $t('prompts.saveFailed')));
    } finally {
      saving = false;
    }
  }

  function confirmDeletePrompt(prompt: SummaryPrompt) {
    if (prompt.is_system_default) {
      toastStore.error($t('prompts.deleteSystemError'));
      return;
    }

    confirmDialog.request(
      $t('prompts.deleteConfirmTitle'),
      $t('prompts.deleteConfirmMessage', { name: prompt.name }),
      () => deletePrompt(prompt),
      {
        confirmText: $t('common.delete'),
        cancelText: $t('prompts.cancel'),
        variant: 'danger',
      }
    );
  }

  async function deletePrompt(prompt: SummaryPrompt) {
    saving = true;

    try {
      await PromptsApi.deletePrompt(prompt.uuid);

      // Remove from list
      allPrompts = allPrompts.filter((p) => p.uuid !== prompt.uuid);

      // Check if we deleted the active prompt
      const wasActivePrompt = selectedPromptId === prompt.uuid;

      // With no user prompt left the server falls back to the built-in default (Universal Content
      // Analyzer), whichever prompt had been active, so ask it which one that is.
      const afterDelete = activeAfterDelete(allPrompts, wasActivePrompt);
      if (afterDelete === 'refetch') {
        try {
          // Load fresh active prompt data - backend will automatically fall back to Universal Content Analyzer
          const activeResponse = await PromptsApi.getActivePrompt();
          selectedPromptId = activeResponse.active_prompt_id;
          activePrompt = activeResponse.active_prompt;

          if (activePrompt && activePrompt.name) {
            toastStore.success(
              $t('prompts.promptDeletedWithFallback', { name: activePrompt.name })
            );
          } else {
            toastStore.success($t('prompts.promptDeletedDefaultActive'));
          }
        } catch (activeErr: unknown) {
          console.error('Error getting fallback active prompt:', activeErr);
          selectedPromptId = null;
          activePrompt = null;
          toastStore.success($t('prompts.promptDeleted'));
        }
      } else if (afterDelete === 'clear') {
        // Just clear the selection if it was active but we still have user prompts
        selectedPromptId = null;
        activePrompt = null;
        toastStore.success($t('prompts.promptDeleted'));
      } else {
        toastStore.success($t('prompts.promptDeleted'));
      }

      if (onSettingsChange) {
        onSettingsChange();
      }
    } catch (err: unknown) {
      console.error('Error deleting prompt:', err);
      toastStore.error(getErrorMessage(err, $t('prompts.deleteFailed')));
    } finally {
      saving = false;
    }
  }

  async function handleShareToggle(prompt: SummaryPrompt) {
    if (prompt.is_system_default) return;
    const newShared = !prompt.is_shared;
    const prevSharedAt = prompt.shared_at;

    // Optimistic update — flip toggle immediately for responsive UI
    allPrompts = withShareState(
      allPrompts,
      prompt.uuid,
      newShared,
      newShared ? new Date().toISOString() : undefined
    );

    saving = true;
    try {
      await PromptsApi.sharePrompt(prompt.uuid, newShared);
      toastStore.success(newShared ? $t('prompts.shareEnabled') : $t('prompts.shareDisabled'));
    } catch (err: unknown) {
      // Rollback on failure
      allPrompts = withShareState(allPrompts, prompt.uuid, !newShared, prevSharedAt);
      console.error('Error toggling share:', err);
      toastStore.error(getErrorMessage(err, $t('prompts.shareFailed')));
    } finally {
      saving = false;
    }
  }

  // Separate prompts by type - exclude speaker_identification from UI
  $: systemPrompts = visibleSystemPrompts(allPrompts);
  $: userPrompts = userPromptsOf(allPrompts);

  function viewPrompt(prompt: SummaryPrompt) {
    viewingPrompt = prompt;
  }

  function closeViewModal() {
    viewingPrompt = null;
  }

  $: isFormValid = isPromptFormValid(formData);

  // Track form changes for dirty state (tags is an array, so JSON compare works)
  $: isDirty = isPromptFormDirty(formData, originalFormData);
</script>

<div class="prompt-settings provider-panel">
  {#if loading}
    <SettingsSkeleton variant="form" count={3} label={$t('prompts.loading')} />
  {:else}
    <!-- System Prompts -->
    {#if systemPrompts.length > 0}
      <div class="saved-configs-section">
        <div class="section-header">
          <h4>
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
            {$t('prompts.systemPrompts')}
          </h4>
        </div>

        <PromptCardList
          variant="system"
          prompts={systemPrompts}
          {selectedPromptId}
          {saving}
          {contentTypes}
          onActivate={setActivePrompt}
          onView={viewPrompt}
        />
      </div>
    {/if}

    <!-- Custom Prompts -->
    <div class="saved-configs-section">
      <div class="section-header">
        <h4>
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
          {$t('prompts.customPrompts')}
        </h4>
        {#if userPrompts.length > 0 || sharedPrompts.length > 0}
          <button
            class="btn btn-primary create-config-button"
            on:click={openCreateForm}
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
      </div>

      {#if userPrompts.length > 0}
        <PromptCardList
          variant="own"
          prompts={userPrompts}
          {selectedPromptId}
          {saving}
          {contentTypes}
          onActivate={setActivePrompt}
          onView={viewPrompt}
          onEdit={openEditForm}
          onDelete={confirmDeletePrompt}
          onShareToggle={handleShareToggle}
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
          <button class="btn btn-primary" on:click={openCreateForm}>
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
        <div class="section-header shared-section-header">
          <h4>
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
            {$t('prompts.sharedByOthers')}
          </h4>
        </div>

        <PromptCardList
          variant="shared"
          prompts={sharedPrompts}
          {selectedPromptId}
          {saving}
          {contentTypes}
          onActivate={setActivePrompt}
          onView={viewPrompt}
          onClone={handleClone}
        />
      </div>
    {/if}
  {/if}

  <PromptFormModal
    isOpen={showCreateForm}
    {editingPrompt}
    bind:formData
    {saving}
    {isDirty}
    {isFormValid}
    {contentTypes}
    onSubmit={savePrompt}
    onClose={() => closeForm()}
  />

  <PromptViewModal prompt={viewingPrompt} onClose={closeViewModal} />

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

  /* Additional styles to match LLM provider structure */
  .section-header h4 {
    font-size: var(--settings-card-title-size);
  }

  .shared-section-header h4 {
    color: var(--primary-on-surface);
  }

  @media (max-width: 768px) {
    .section-header {
      flex-direction: column;
      align-items: stretch;
      gap: var(--space-4);
    }
  }
</style>
