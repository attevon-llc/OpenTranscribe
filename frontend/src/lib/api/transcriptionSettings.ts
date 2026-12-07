/**
 * API service for transcription user settings
 *
 * Manages user preferences for transcription behavior including:
 * - Diarization source and ASR engine family
 * - Garbage segment cleanup settings
 */

import axiosInstance from '$lib/axios';

/**
 * Valid diarization source options
 * - provider: Automatic: the transcription provider's speaker labels, or this server when the
 *   provider returns text only
 * - local: Always detect speakers on this server
 * - pyannote: Use pyannote.ai cloud diarization
 * - asr_config: Another saved ASR provider's speaker labels (`diarization_asr_config_uuid`)
 * - off: No diarization
 */
export type DiarizationSource = 'provider' | 'local' | 'pyannote' | 'asr_config' | 'off';

/**
 * Which model family the engine uses (#366)
 * - auto: the engine picks by speed and language (Parakeet where it fits, else Whisper)
 * - parakeet: NVIDIA Parakeet; fastest, 25 European languages
 * - whisper: Whisper; slower, about 99 languages
 */
export type AsrFamily = 'auto' | 'parakeet' | 'whisper';

/**
 * Language option with code and display name
 */
export interface LanguageOption {
  code: string;
  name: string;
}

/**
 * System-level transcription defaults from environment configuration
 */
export interface TranscriptionSystemDefaults {
  garbage_cleanup_enabled: boolean;
  garbage_cleanup_threshold: number;
  available_source_languages: Record<string, string>;
  available_llm_output_languages: Record<string, string>;
  common_languages: string[];
  vad_threshold: number;
  vad_min_silence_ms: number;
  vad_min_speech_ms: number;
  vad_speech_pad_ms: number;
  hallucination_silence_threshold: number | null;
  repetition_penalty: number;
  diarization_source_default: DiarizationSource;
  valid_diarization_sources: DiarizationSource[];
  asr_family_default: AsrFamily;
  valid_asr_families: AsrFamily[];
}

/**
 * User transcription settings
 */
export interface TranscriptionSettings {
  garbage_cleanup_enabled: boolean;
  garbage_cleanup_threshold: number;
  source_language: string;
  translate_to_english: boolean;
  llm_output_language: string;
  vad_threshold: number;
  vad_min_silence_ms: number;
  vad_min_speech_ms: number;
  vad_speech_pad_ms: number;
  hallucination_silence_threshold: number | null;
  repetition_penalty: number;
  diarization_source: DiarizationSource;
  /** The saved ASR config named as the speaker detector; set only for `asr_config`. */
  diarization_asr_config_uuid?: string | null;
  /** The user's engine preference, else the deployment default. */
  asr_family: AsrFamily;
  /** False on the Python path, where `asr_family` has no effect. */
  engine_backend_active: boolean;
}

/**
 * Request payload for updating transcription settings
 */
export interface TranscriptionSettingsUpdate {
  garbage_cleanup_enabled?: boolean;
  garbage_cleanup_threshold?: number;
  source_language?: string;
  translate_to_english?: boolean;
  llm_output_language?: string;
  vad_threshold?: number;
  vad_min_silence_ms?: number;
  vad_min_speech_ms?: number;
  vad_speech_pad_ms?: number;
  hallucination_silence_threshold?: number | null;
  repetition_penalty?: number;
  diarization_source?: DiarizationSource;
  diarization_asr_config_uuid?: string | null;
  asr_family?: AsrFamily;
}

/**
 * Response from reset endpoint
 */
export interface TranscriptionSettingsResetResponse {
  message: string;
  default_settings: TranscriptionSettings;
}

/**
 * Default transcription settings (client-side fallback)
 * These should match the backend defaults
 */
export const DEFAULT_TRANSCRIPTION_SETTINGS: TranscriptionSettings = {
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
  asr_family: 'auto',
  engine_backend_active: false,
};

/**
 * Get user's transcription settings
 */
export async function getTranscriptionSettings(): Promise<TranscriptionSettings> {
  const response = await axiosInstance.get('/user-settings/transcription');
  return response.data;
}

/**
 * Update user's transcription settings
 */
export async function updateTranscriptionSettings(
  settings: TranscriptionSettingsUpdate
): Promise<TranscriptionSettings> {
  const response = await axiosInstance.put('/user-settings/transcription', settings);
  return response.data;
}

/** The field groups the backend can reset independently (`?group=`). */
export type TranscriptionSettingsGroup = 'language' | 'accuracy' | 'speakers' | 'engine';

/**
 * Reset transcription settings to system defaults. With a group, only that
 * group's fields are reset; without one, every field is.
 */
export async function resetTranscriptionSettings(
  group?: TranscriptionSettingsGroup
): Promise<TranscriptionSettingsResetResponse> {
  const response = group
    ? await axiosInstance.delete('/user-settings/transcription', { params: { group } })
    : await axiosInstance.delete('/user-settings/transcription');
  return response.data;
}

/**
 * Get system default values for transcription settings
 */
export async function getTranscriptionSystemDefaults(): Promise<TranscriptionSystemDefaults> {
  const response = await axiosInstance.get('/user-settings/transcription/system-defaults');
  return response.data;
}

/**
 * Models the server routes to the CPU worker, where speaker detection never runs. Mirrors
 * `LIGHTWEIGHT_MODELS` in `backend/app/transcription/config.py`; used only to hide inputs
 * that cannot apply, the server stays the authority.
 */
const LIGHTWEIGHT_MODELS = new Set(['tiny', 'tiny.en', 'base', 'base.en']);

export function isLightweightModel(model: string | null | undefined): boolean {
  return !!model && LIGHTWEIGHT_MODELS.has(model);
}

/**
 * Group languages into "common" and "other" categories for better UI organization
 */
export function groupLanguages(
  allLanguages: Record<string, string>,
  commonCodes: string[]
): { common: LanguageOption[]; other: LanguageOption[] } {
  const commonSet = new Set(commonCodes);
  const common: LanguageOption[] = [];
  const other: LanguageOption[] = [];

  for (const [code, name] of Object.entries(allLanguages)) {
    const option: LanguageOption = { code, name };
    if (commonSet.has(code)) {
      common.push(option);
    } else {
      other.push(option);
    }
  }

  // Sort common languages by their position in commonCodes array
  common.sort((a, b) => commonCodes.indexOf(a.code) - commonCodes.indexOf(b.code));
  // Sort other languages alphabetically by name
  other.sort((a, b) => a.name.localeCompare(b.name));

  return { common, other };
}
