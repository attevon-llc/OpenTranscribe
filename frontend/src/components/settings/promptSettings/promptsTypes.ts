import type { Writable } from 'svelte/store';
import type { ConfirmDialog } from '$lib/ui/confirmDialog';
import type { SummaryPrompt } from '$lib/api/prompts';

export interface PromptsState {
  loading: boolean;
  saving: boolean;
  allPrompts: SummaryPrompt[];
  sharedPrompts: SummaryPrompt[];
  activePrompt: SummaryPrompt | null;
  /** UUID of the active prompt. */
  selectedPromptId: string | null;
}

/** What the request helpers share: the state store plus the panel's hooks. */
export interface PromptsContext {
  state: Writable<PromptsState>;
  patch: (p: Partial<PromptsState>) => void;
  tr: (key: string, params?: Record<string, string>) => string;
  notify: () => void;
  confirmDialog: ConfirmDialog;
}
