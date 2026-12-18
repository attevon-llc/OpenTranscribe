/**
 * The Settings modal's Recording form: its field state and the load, save and reset flow over
 * `recordingSettings.ts`.
 *
 * A per-modal factory (not a module singleton) so the values and the changed flag outlive the
 * panel while the user visits another section, as the modal's own variables used to. The modal
 * mirrors `changed` into the dirty state of the settings store.
 */
import { get, writable, type Readable } from 'svelte/store';
import type { RecordingSettings } from '$lib/api/userSettings';
import { settingsModalStore } from '$stores/settingsModalStore';
import { t } from '$stores/locale';
import { loadRecording, resetRecording, saveRecording } from '$lib/settings/recordingSettings';

export interface RecordingFormState {
  maxDuration: number;
  quality: RecordingSettings['recording_quality'];
  autoStop: boolean;
  /** The form differs from what was last loaded or saved. */
  changed: boolean;
  loading: boolean;
}

export interface RecordingForm {
  /** Fields are written with `bind:value={$form.maxDuration}`; `changed` is set by `markChanged`. */
  subscribe: Readable<RecordingFormState>['subscribe'];
  set(state: RecordingFormState): void;
  update(fn: (state: RecordingFormState) => RecordingFormState): void;
  load(): Promise<void>;
  save(): Promise<void>;
  reset(): Promise<void>;
  markChanged(): void;
}

export function createRecordingForm(): RecordingForm {
  const state = writable<RecordingFormState>({
    maxDuration: 120,
    quality: 'high',
    autoStop: true,
    changed: false,
    loading: false,
  });
  const tr = (key: string, vars?: Record<string, unknown>) => get(t)(key, vars);
  const patch = (partial: Partial<RecordingFormState>) =>
    state.update((current) => ({ ...current, ...partial }));

  async function load() {
    patch({ loading: true });
    const settings = await loadRecording(tr);
    if (settings) {
      patch({
        maxDuration: settings.max_recording_duration,
        quality: settings.recording_quality,
        autoStop: settings.auto_stop_enabled,
        changed: false,
      });
    }
    patch({ loading: false });
  }

  async function save() {
    patch({ loading: true });
    const current = get(state);
    const settings: RecordingSettings = {
      max_recording_duration: current.maxDuration,
      recording_quality: current.quality,
      auto_stop_enabled: current.autoStop,
    };
    if (await saveRecording(settings, tr)) {
      patch({ changed: false });
      settingsModalStore.clearDirty('recording');
    }
    patch({ loading: false });
  }

  async function reset() {
    patch({ loading: true });
    if (await resetRecording(tr, load)) {
      patch({ changed: false });
      settingsModalStore.clearDirty('recording');
    }
    patch({ loading: false });
  }

  function markChanged() {
    patch({ changed: true });
    settingsModalStore.setDirty('recording', true);
  }

  return {
    subscribe: state.subscribe,
    set: state.set,
    update: state.update,
    load,
    save,
    reset,
    markChanged,
  };
}
