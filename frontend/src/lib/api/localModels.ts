/**
 * Local model library (issue #1246): the catalog with what the engine has installed and serves,
 * and the one install the engine runs. super_admin only; 409 `local_asr_unavailable` on lite.
 * Mirrors `backend/app/schemas/local_models.py`. Literal URLs on purpose (the route-has-a-caller
 * scanner reads them).
 */

import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

/** Where the engine's install of one model stands, or how the last one ended. */
export type LocalModelInstallState = components['schemas']['LocalModelInstallState'];

/** A precision the engine can serve a native Whisper model at. */
export type PrecisionName = components['schemas']['PrecisionOption']['precision'];

/** One precision with its disclosure: the measured trade against the default, or null. */
export type PrecisionOption = components['schemas']['PrecisionOption'];

export type LanguageSupport = 'multilingual' | 'english_only' | 'english_optimized';

export type ModelFamily = 'whisper' | 'parakeet';

export type RecommendedTask = 'speed' | 'multilingual' | 'translation' | 'light_gpu' | 'cpu';

export type CatalogProfile = 'self_hosted' | 'hosted';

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
  /** The engine has the model's set on disk, verified against its pinned hashes. */
  installed: boolean;
  /** The engine serves it now; a set installed since the engine started is served after a restart. */
  served: boolean;
  /** The install in progress, or the last one that ended. */
  install?: LocalModelInstallState | null;
  is_active: boolean;
  /** The precisions the engine can serve this model at, the default first; empty: no choice. */
  precisions?: PrecisionOption[];
  /** The precision the engine serves the model at (or will). */
  precision?: PrecisionName | null;
  /** The chosen precision applies from the model's next load (the default model: next start). */
  precision_pending?: boolean;
}

/** An NVIDIA streaming model of the live engine: licence accepted and model installed here. */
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
  /** The engine has the model's set on disk, verified. */
  installed: boolean;
  install?: LocalModelInstallState | null;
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
  /** The engine answered; when false no install state is known. */
  engine_reachable: boolean;
  /** The model whose install is in progress, if any. */
  installing?: string | null;
  active_model: string;
}

export async function getLocalModelCatalog(): Promise<LocalModelCatalog> {
  const response = await axiosInstance.get('/admin/local-models');
  return response.data;
}

/** `acknowledgedLicenceId` is required for a restricted (non-commercial) model, else omitted. */
export async function installLocalModel(
  modelId: string,
  acknowledgedLicenceId?: string
): Promise<LocalModelInstallState> {
  const response = await axiosInstance.post('/admin/local-models/install', {
    model_id: modelId,
    ...(acknowledgedLicenceId ? { acknowledged_licence_id: acknowledgedLicenceId } : {}),
  });
  return response.data;
}

export async function cancelLocalModelInstall(
  modelId: string
): Promise<{ model_id: string; cancelled: boolean }> {
  const response = await axiosInstance.post('/admin/local-models/install/cancel', {
    model_id: modelId,
  });
  return response.data;
}

/** Removes an installed model's files through the engine; `removed` is false when none were left. */
export async function uninstallLocalModel(
  modelId: string
): Promise<{ model_id: string; removed: boolean }> {
  const response = await axiosInstance.post('/admin/local-models/uninstall', {
    model_id: modelId,
  });
  return response.data;
}

export async function acceptModelLicence(modelId: string, licenceVersion: string): Promise<void> {
  await axiosInstance.post('/admin/local-models/licence-acceptances', {
    model_id: modelId,
    licence_version: licenceVersion,
  });
}

/** Serve an installed model at one of the precisions the catalog lists for it (an engine job). */
export async function setLocalModelPrecision(
  modelId: string,
  precision: PrecisionName
): Promise<LocalModelInstallState> {
  const response = await axiosInstance.post('/admin/local-models/precision', {
    model_id: modelId,
    precision,
  });
  return response.data;
}
