/**
 * Local Whisper model library (issue #1246): the catalog with what is on disk, plus the one
 * download. super_admin only; 409 `local_asr_unavailable` on lite. Mirrors
 * `backend/app/schemas/local_models.py`. Literal URLs on purpose (the route-has-a-caller scanner
 * reads them).
 */

import axiosInstance from '$lib/axios';

type DownloadStatus = 'queued' | 'downloading' | 'verifying' | 'completed' | 'failed' | 'cancelled';

export type LanguageSupport = 'multilingual' | 'english_only' | 'english_optimized';

export type ModelFamily = 'whisper' | 'parakeet';

export type RecommendedTask = 'speed' | 'multilingual' | 'translation' | 'light_gpu' | 'cpu';

export type CatalogProfile = 'self_hosted' | 'hosted';

export interface LocalModelDownloadState {
  model_id: string;
  status: DownloadStatus;
  bytes_done: number;
  bytes_total: number | null;
  percent: number | null;
  error_code: string | null;
  updated_at: string;
}

export interface LocalModelEntry {
  id: string;
  display_name: string;
  repo_id: string;
  approx_bytes: number;
  vram_hint_gb: number;
  language_support: LanguageSupport;
  supports_translation: boolean;
  is_default: boolean;
  family: ModelFamily;
  language_count: number;
  timestamp_grid_ms: number;
  licence_id: string;
  licence_url: string;
  commercial_use: boolean;
  /** Non-commercial weights: the download needs the licence acknowledged first. */
  restricted: boolean;
  /** The tasks this model is the recommended pick for. */
  recommended_for: RecommendedTask[];
  /** The operator must accept the licence before the model is offered or loaded (D15). */
  licence_acceptance_required: boolean;
  licence_accepted: boolean;
  /** sha256 of the licence file an acceptance must name; null when none is required. */
  licence_version: string | null;
  downloaded: boolean;
  partial: boolean;
  present_bytes: number;
  is_active: boolean;
}

/** An NVIDIA streaming model of the live engine: installed on the server, licence accepted here. */
export interface StreamingModelEntry {
  /** The engine's model set name; also what an acceptance names. */
  id: string;
  display_name: string;
  approx_bytes: number;
  multilingual: boolean;
  language_count: number;
  licence_id: string;
  licence_name: string;
  licence_url: string;
  model_card_url: string;
  licence_acceptance_required: boolean;
  licence_accepted: boolean;
  /** sha256 of the model card the acceptance must name. */
  licence_version: string;
  /** The engine runs live sessions on this model now; null when it could not be asked. */
  serving: boolean | null;
}

/** What the licence dialog needs of a model (a catalog row or a streaming model). */
export type LicensedEntry = Pick<
  LocalModelEntry,
  'id' | 'display_name' | 'licence_id' | 'licence_url' | 'licence_version'
>;

export interface LocalModelCatalog {
  models: LocalModelEntry[];
  /** The NVIDIA streaming models of the live engine. */
  streaming_models?: StreamingModelEntry[];
  /** The deployment's profile; the list holds only the models it offers. */
  profile: CatalogProfile;
  download: LocalModelDownloadState | null;
  free_bytes: number;
  cache_writable: boolean;
  active_model: string;
}

/** The `local_model_download` WebSocket payload (no `updated_at`). */
export interface LocalModelDownloadEvent {
  model_id: string;
  status: DownloadStatus;
  bytes_done: number;
  bytes_total: number | null;
  percent: number | null;
  error_code: string | null;
}

export async function getLocalModelCatalog(): Promise<LocalModelCatalog> {
  const response = await axiosInstance.get('/admin/local-models');
  return response.data;
}

/** `acknowledgedLicenceId` is required for a restricted (non-commercial) model, else omitted. */
export async function startLocalModelDownload(
  modelId: string,
  acknowledgedLicenceId?: string
): Promise<LocalModelDownloadState> {
  const response = await axiosInstance.post('/admin/local-models/download', {
    model_id: modelId,
    ...(acknowledgedLicenceId ? { acknowledged_licence_id: acknowledgedLicenceId } : {}),
  });
  return response.data;
}

export async function cancelLocalModelDownload(): Promise<LocalModelDownloadState> {
  const response = await axiosInstance.post('/admin/local-models/download/cancel');
  return response.data;
}

export async function acceptModelLicence(modelId: string, licenceVersion: string): Promise<void> {
  await axiosInstance.post('/admin/local-models/licence-acceptances', {
    model_id: modelId,
    licence_version: licenceVersion,
  });
}
