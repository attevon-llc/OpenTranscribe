/**
 * The Prompts settings section's data and actions: the lists the cards show, the active prompt,
 * and every request that changes them (activate, clone, save, delete, share).
 *
 * A per-panel factory. The panel keeps only form open/close state; confirmations and the
 * `onSettingsChange` notification are handed in.
 */
import { get, writable, type Readable } from 'svelte/store';
import { PromptsApi, type SummaryPrompt } from '$lib/api/prompts';
import type { ConfirmDialog } from '$lib/ui/confirmDialog';
import { toastStore } from '$stores/toast';
import { t } from '$stores/locale';
import { getErrorMessage } from '$lib/utils/apiError';
import { defaultPromptId, findPromptById, splitLoadedPrompts } from '$lib/settings/promptList';
import type { PromptFormData } from '$lib/settings/promptForm';
import type { PromptsState } from './promptsTypes';
import { createPromptRemovalActions } from './promptsRemoval';

export interface PromptsController extends Readable<PromptsState> {
  load(): Promise<void>;
  setActive(promptId: string): Promise<void>;
  clone(prompt: SummaryPrompt): Promise<void>;
  /** Creates or updates; true when the request succeeded (the caller closes the form). */
  save(editing: SummaryPrompt | null, form: PromptFormData): Promise<boolean>;
  confirmDelete(prompt: SummaryPrompt): void;
  toggleShare(prompt: SummaryPrompt): Promise<void>;
}

export function createPromptsController(
  confirmDialog: ConfirmDialog,
  onSettingsChange: (() => void) | null
): PromptsController {
  const state = writable<PromptsState>({
    loading: false,
    saving: false,
    allPrompts: [],
    sharedPrompts: [],
    activePrompt: null,
    selectedPromptId: null,
  });
  const patch = (p: Partial<PromptsState>) => state.update((s) => ({ ...s, ...p }));
  const tr = (key: string, params?: Record<string, string>) => get(t)(key, params);
  const notify = () => onSettingsChange?.();
  const ctx = { state, patch, tr, notify, confirmDialog };

  async function load() {
    patch({ loading: true });
    try {
      const [promptsResponse, activeResponse] = await Promise.all([
        PromptsApi.getAllPrompts({ include_system: true, include_user: true }),
        PromptsApi.getActivePrompt(),
      ]);
      // Shared prompts are the non-owner, non-system ones.
      const split = splitLoadedPrompts(promptsResponse);
      patch({
        allPrompts: split.own,
        sharedPrompts: split.shared,
        activePrompt: activeResponse.active_prompt,
        selectedPromptId: activeResponse.active_prompt_id,
      });
      // Auto-select the universal prompt if none is selected.
      if (!activeResponse.active_prompt_id && split.own.length > 0) {
        const fallbackId = defaultPromptId(split.own);
        if (fallbackId) await setActive(fallbackId);
      }
    } catch (err: unknown) {
      console.error('Error loading prompts:', err);
      toastStore.error(getErrorMessage(err, tr('prompts.loadFailed')));
    } finally {
      patch({ loading: false });
    }
  }

  async function setActive(promptId: string) {
    patch({ saving: true });
    try {
      await PromptsApi.setActivePrompt({ prompt_id: promptId });
      const s = get(state);
      patch({
        selectedPromptId: promptId,
        activePrompt: findPromptById(promptId, s.allPrompts, s.sharedPrompts),
      });
      toastStore.success(tr('prompts.activePromptUpdated'));
      notify();
    } catch (err: unknown) {
      console.error('Error setting active prompt:', err);
      toastStore.error(getErrorMessage(err, tr('prompts.setActiveFailed')));
    } finally {
      patch({ saving: false });
    }
  }

  async function clone(prompt: SummaryPrompt) {
    patch({ saving: true });
    try {
      await PromptsApi.clonePrompt(prompt.uuid);
      await load();
      toastStore.success(tr('prompts.cloneSuccess'));
      notify();
    } catch (err: unknown) {
      console.error('Error cloning prompt:', err);
      const status = (err as { response?: { status?: number } })?.response?.status;
      const fallback = status === 400 ? tr('prompts.cloneLimitReached') : tr('prompts.cloneFailed');
      toastStore.error(getErrorMessage(err, fallback));
    } finally {
      patch({ saving: false });
    }
  }

  async function save(editing: SummaryPrompt | null, form: PromptFormData): Promise<boolean> {
    if (!form.name.trim() || !form.prompt_text.trim()) {
      toastStore.error(tr('prompts.nameAndTextRequired'));
      return false;
    }
    patch({ saving: true });
    try {
      if (editing) {
        const updated = await PromptsApi.updatePrompt(editing.uuid, form);
        state.update((s) => ({
          ...s,
          allPrompts: s.allPrompts.map((p) => (p.uuid === updated.uuid ? updated : p)),
        }));
        toastStore.success(tr('prompts.promptUpdated'));
      } else {
        const created = await PromptsApi.createPrompt(form);
        state.update((s) => ({ ...s, allPrompts: [...s.allPrompts, created] }));
        toastStore.success(tr('prompts.promptCreated'));
      }
      notify();
      return true;
    } catch (err: unknown) {
      console.error('Error saving prompt:', err);
      toastStore.error(getErrorMessage(err, tr('prompts.saveFailed')));
      return false;
    } finally {
      patch({ saving: false });
    }
  }

  return {
    subscribe: state.subscribe,
    load,
    setActive,
    clone,
    save,
    ...createPromptRemovalActions(ctx),
  };
}
