/**
 * The Prompts section's delete (with its server-side fallback) and optimistic share toggle,
 * split from `promptsState.ts` to keep each file to one concern.
 */
import { get } from 'svelte/store';
import { PromptsApi, type SummaryPrompt } from '$lib/api/prompts';
import { toastStore } from '$stores/toast';
import { getErrorMessage } from '$lib/utils/apiError';
import { activeAfterDelete } from '$lib/settings/promptList';
import { withShareState } from '$lib/settings/shareState';
import type { PromptsContext } from './promptsTypes';

export function createPromptRemovalActions(ctx: PromptsContext) {
  const { state, patch, tr, notify, confirmDialog } = ctx;

  function confirmDelete(prompt: SummaryPrompt) {
    if (prompt.is_system_default) {
      toastStore.error(tr('prompts.deleteSystemError'));
      return;
    }
    confirmDialog.request(
      tr('prompts.deleteConfirmTitle'),
      tr('prompts.deleteConfirmMessage', { name: prompt.name }),
      () => remove(prompt),
      { confirmText: tr('common.delete'), cancelText: tr('prompts.cancel'), variant: 'danger' }
    );
  }

  /** Reads the active prompt the server fell back to after the last user prompt went away. */
  async function refetchActive() {
    try {
      const active = await PromptsApi.getActivePrompt();
      patch({ selectedPromptId: active.active_prompt_id, activePrompt: active.active_prompt });
      if (active.active_prompt && active.active_prompt.name) {
        toastStore.success(
          tr('prompts.promptDeletedWithFallback', { name: active.active_prompt.name })
        );
      } else {
        toastStore.success(tr('prompts.promptDeletedDefaultActive'));
      }
    } catch (activeErr: unknown) {
      console.error('Error getting fallback active prompt:', activeErr);
      patch({ selectedPromptId: null, activePrompt: null });
      toastStore.success(tr('prompts.promptDeleted'));
    }
  }

  async function remove(prompt: SummaryPrompt) {
    patch({ saving: true });
    try {
      await PromptsApi.deletePrompt(prompt.uuid);
      const wasActive = get(state).selectedPromptId === prompt.uuid;
      const allPrompts = get(state).allPrompts.filter((p) => p.uuid !== prompt.uuid);
      patch({ allPrompts });

      // With no user prompt left the server falls back to the built-in default, whichever
      // prompt had been active, so ask it which one that is.
      const afterDelete = activeAfterDelete(allPrompts, wasActive);
      if (afterDelete === 'refetch') {
        await refetchActive();
      } else {
        if (afterDelete === 'clear') patch({ selectedPromptId: null, activePrompt: null });
        toastStore.success(tr('prompts.promptDeleted'));
      }
      notify();
    } catch (err: unknown) {
      console.error('Error deleting prompt:', err);
      toastStore.error(getErrorMessage(err, tr('prompts.deleteFailed')));
    } finally {
      patch({ saving: false });
    }
  }

  async function toggleShare(prompt: SummaryPrompt) {
    if (prompt.is_system_default) return;
    const newShared = !prompt.is_shared;
    const prevSharedAt = prompt.shared_at;
    const setShare = (shared: boolean, at: string | null | undefined) =>
      state.update((s) => ({
        ...s,
        allPrompts: withShareState(s.allPrompts, prompt.uuid, shared, at),
      }));

    // Optimistic: flip the toggle at once, roll back on failure.
    setShare(newShared, newShared ? new Date().toISOString() : undefined);
    patch({ saving: true });
    try {
      await PromptsApi.sharePrompt(prompt.uuid, newShared);
      toastStore.success(newShared ? tr('prompts.shareEnabled') : tr('prompts.shareDisabled'));
    } catch (err: unknown) {
      setShare(!newShared, prevSharedAt);
      console.error('Error toggling share:', err);
      toastStore.error(getErrorMessage(err, tr('prompts.shareFailed')));
    } finally {
      patch({ saving: false });
    }
  }

  return { confirmDelete, toggleShare };
}
