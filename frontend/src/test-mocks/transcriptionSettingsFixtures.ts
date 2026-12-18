/**
 * Stubs and fixtures shared by the Transcription settings suites (`TranscriptionAccuracySettings.*`,
 * `TranscriptionLanguageSettings`, `SpeakerDetectionSettings.*`). `vi.mock` is hoisted and stays in
 * each test file; the module factories and the stubs they hand out live here:
 * `const mocks = await vi.hoisted(() => import('$testMocks/transcriptionSettingsFixtures'));` then
 * `vi.mock('$lib/api/transcriptionSettings', () => mocks.transcriptionSettingsModule())`.
 *
 * Imports no app module: this file loads before the suite's mocks are registered, so an app import
 * here would pull the real module in ahead of its mock.
 */
import { vi } from 'vitest';

/** The four transcription-settings calls the forms make. */
export const api = {
  getTranscriptionSettings: vi.fn(),
  getTranscriptionSystemDefaults: vi.fn(),
  updateTranscriptionSettings: vi.fn(),
  resetTranscriptionSettings: vi.fn(),
};

/** The real `$lib/api/transcriptionSettings` with the four calls swapped for `api`. */
export const transcriptionSettingsModule = async () => ({
  ...(await vi.importActual<typeof import('$lib/api/transcriptionSettings')>(
    '$lib/api/transcriptionSettings'
  )),
  ...api,
});

/** `$lib/api/pipeline` as Speaker Detection reads it. */
export const pipelineApi = { getPipelineView: vi.fn() };

/** `ASRSettingsApi` as Speaker Detection reads it: the saved connections and the provider catalog. */
export const asrApi = {
  getSettings: vi.fn(),
  getProviders: vi.fn(),
  getProviderDisplayName: (provider: string) => provider,
};

/** `$lib/api/asrSettings` handing out `asrApi`. */
export const asrSettingsModule = () => ({ ASRSettingsApi: asrApi });

/** `$lib/api/asrSettings` for the forms that only read the ASR status. */
export const asrStatusModule = () => ({
  ASRSettingsApi: {
    getStatus: vi.fn().mockResolvedValue({}),
    getProviderDisplayName: (provider: string) => provider,
  },
});

/** `$lib/api/pyannoteCredential` whose stored key is `configured` and never tested. */
export const pyannoteCredentialModule = (configured: boolean) => ({
  getPyannoteCredential: vi.fn().mockResolvedValue({
    configured,
    locked: false,
    test_status: null,
    test_message: null,
    last_tested: null,
    updated_at: null,
  }),
  savePyannoteCredential: vi.fn(),
  deletePyannoteCredential: vi.fn(),
  testPyannoteCredential: vi.fn(),
});

export const SETTINGS = {
  garbage_cleanup_enabled: true,
  garbage_cleanup_threshold: 50,
  source_language: 'auto',
  translate_to_english: false,
  llm_output_language: 'en',
  vad_threshold: 0.5,
  vad_min_silence_ms: 2000,
  vad_min_speech_ms: 250,
  vad_speech_pad_ms: 400,
  hallucination_silence_threshold: null,
  repetition_penalty: 1.0,
  diarization_source: 'provider',
};

const SYSTEM_DEFAULTS = {
  garbage_cleanup_threshold: 50,
  diarization_source_default: 'provider',
  available_source_languages: { auto: 'Auto-detect', en: 'English' },
  available_llm_output_languages: { en: 'English', de: 'German' },
  common_languages: ['auto', 'en'],
};

/**
 * Loads `settings` and `defaults` into the form and makes a save echo the merged settings back.
 * Call after `vi.clearAllMocks()`.
 */
export const stubTranscriptionSettings = (
  settings: Record<string, unknown> = SETTINGS,
  defaults: Record<string, unknown> = SYSTEM_DEFAULTS
) => {
  api.getTranscriptionSettings.mockResolvedValue({ ...settings });
  api.getTranscriptionSystemDefaults.mockResolvedValue(structuredClone(defaults));
  api.updateTranscriptionSettings.mockImplementation(async (update) => ({
    ...settings,
    ...update,
  }));
};

/** Speaker Detection's pipeline view, with no saved ASR connection and an empty provider catalog. */
export const stubSpeakerDetectionProviders = (pipelineView: unknown) => {
  pipelineApi.getPipelineView.mockResolvedValue(pipelineView);
  asrApi.getSettings.mockResolvedValue({
    configurations: [],
    shared_configurations: [],
    active_configuration_uuid: undefined,
    total: 0,
  });
  asrApi.getProviders.mockResolvedValue({ providers: [] });
};
