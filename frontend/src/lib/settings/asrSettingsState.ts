/**
 * One shared copy of the ASR settings for the Transcription tabs (Model, Cloud providers,
 * Provider policy). The tabs are separate panels that mount on first visit, but they show
 * one state: activating a provider on Cloud providers changes what the Model tab says is in
 * use. `TranscriptionSection` creates one store and hands it to every panel; a panel calls
 * `ensureLoaded()` on mount (one request round however many panels mount) and writes back
 * what a change did with `update`.
 */
import { writable, type Readable } from 'svelte/store';
import { ASRSettingsApi } from '$lib/api/asrSettings';
import { loadAsrSettings, type AsrSettingsBundle } from '$lib/settings/asrSettingsLoader';

type ActiveLocalModel = NonNullable<AsrSettingsBundle['localModel']>;

export interface AsrSettingsState extends Omit<AsrSettingsBundle, 'localModel'> {
  loaded: boolean;
  loading: boolean;
  loadFailed: boolean;
  /** This server's active model (short name), '' when unknown or not requested. */
  activeLocalModel: string;
  localModelInfo: ActiveLocalModel['model_info'] | null;
  localModelReplacement: ActiveLocalModel['model_replacement'] | null;
}

export interface AsrSettingsStore extends Readable<AsrSettingsState> {
  /** Loads once; later calls share the first round. */
  ensureLoaded(): Promise<void>;
  /** Re-reads everything (after a save, delete or test). */
  reload(): Promise<void>;
  /** Re-reads only this server's model card (after a library switch). */
  refreshLocalModel(): Promise<void>;
  update(change: (state: AsrSettingsState) => AsrSettingsState): void;
}

export interface AsrCaps {
  userProviders: boolean;
  modelSelection: boolean;
}

const EMPTY: AsrSettingsState = {
  loaded: false,
  loading: false,
  loadFailed: false,
  providers: [],
  configurations: [],
  sharedConfigurations: [],
  activeConfigurationId: null,
  usingLocalDefault: true,
  isLite: false,
  diarizationSource: null,
  diarizerConfigUuid: null,
  activeLocalModel: '',
  localModelInfo: null,
  localModelReplacement: null,
};

function localModelFields(model: ActiveLocalModel | null) {
  return {
    activeLocalModel: model?.active_model ?? '',
    localModelInfo: model?.model_info ?? null,
    localModelReplacement: model?.model_replacement ?? null,
  };
}

export function createAsrSettingsState(caps: AsrCaps): AsrSettingsStore {
  const store = writable<AsrSettingsState>({ ...EMPTY });
  let inFlight: Promise<void> | null = null;

  async function reload(): Promise<void> {
    store.update((s) => ({ ...s, loading: true, loadFailed: false }));
    try {
      const { localModel, ...bundle } = await loadAsrSettings(caps);
      store.set({
        ...bundle,
        ...localModelFields(localModel),
        loaded: true,
        loading: false,
        loadFailed: false,
      });
    } catch (err) {
      store.update((s) => ({ ...s, loading: false, loadFailed: true }));
      throw err;
    }
  }

  return {
    subscribe: store.subscribe,
    update: store.update,
    reload,
    ensureLoaded() {
      // A failed first load is not cached: the next panel to mount tries again.
      inFlight ??= reload().catch((err: unknown) => {
        inFlight = null;
        throw err;
      });
      return inFlight;
    },
    async refreshLocalModel() {
      const model = await ASRSettingsApi.getActiveLocalModel().catch(() => null);
      if (model) store.update((s) => ({ ...s, ...localModelFields(model) }));
    },
  };
}
