/**
 * The ASR engine picker's options (#366): which model family the engine uses.
 *
 * The server owns the allowed values (`valid_asr_families`) and the default; this only maps each
 * to its translated label and one-line trade-off. `engine_backend_active` comes with the settings:
 * on the Python path the choice has no effect, so the picker is disabled and says why.
 */
import type { AsrFamily } from '$lib/api/transcriptionSettings';

export interface AsrFamilyOption {
  id: AsrFamily;
  labelKey: string;
  hintKey: string;
}

/**
 * Literal keys (no key is built from a variable: `keyMaps.test.ts`). Whisper first: it is the
 * default (one file model); Auto and Parakeet are opt-in.
 */
export const ASR_FAMILY_OPTIONS: readonly AsrFamilyOption[] = [
  {
    id: 'whisper',
    labelKey: 'settings.asrEngine.whisper.label',
    hintKey: 'settings.asrEngine.whisper.hint',
  },
  {
    id: 'auto',
    labelKey: 'settings.asrEngine.auto.label',
    hintKey: 'settings.asrEngine.auto.hint',
  },
  {
    id: 'parakeet',
    labelKey: 'settings.asrEngine.parakeet.label',
    hintKey: 'settings.asrEngine.parakeet.hint',
  },
];

export interface PickerState {
  disabled: boolean;
  /** Explain that the engine backend is not active (the choice would do nothing). */
  showInactiveNote: boolean;
}

export function pickerState(
  settings: { engine_backend_active: boolean } | null,
  saving: boolean
): PickerState {
  const inactive = settings !== null && !settings.engine_backend_active;
  return { disabled: settings === null || inactive || saving, showInactiveNote: inactive };
}
