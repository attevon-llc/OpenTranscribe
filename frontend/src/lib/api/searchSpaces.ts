/**
 * Embedding spaces and tenant moves (#978 phase 2): the platform admin's overview, allow-list and
 * run history (`/search/spaces`, `/search/allowed-models`, `/search/space-runs`,
 * `/search/personal-model`) and an organization's own model (`/org-admin/search-model`).
 *
 * Wire types are aliases of the generated contract. Literal paths on purpose: the
 * route-has-a-caller scanner reads them. A refused request answers 409 with a typed
 * `detail.reason`; `refusalReason` reads it so a screen can say it in the person's language.
 */
import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

type Schemas = components['schemas'];

export type SearchSpacesOverview = Schemas['SearchSpacesOverview'];
export type ServedSlot = Schemas['ServedSlot'];
export type SpaceStat = Schemas['SpaceStat'];
export type SpaceRun = Schemas['SpaceRun'];
export type SpaceRunPage = Schemas['SpaceRunPage'];
export type TenantSearchModel = Schemas['TenantSearchModel'];
export type LanguageMix = Schemas['LanguageMix'];
export type MoveRefusalReason = Schemas['MoveRefusalDetail']['reason'];

/** The typed reason of a refused move or allow-list change (HTTP 409), else undefined. */
export function refusalReason(error: unknown): MoveRefusalReason | undefined {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } })
    ?.response;
  if (response?.status !== 409) return undefined;
  const reason = (response.data?.detail as { reason?: unknown } | undefined)?.reason;
  return typeof reason === 'string' ? (reason as MoveRefusalReason) : undefined;
}

export class SearchSpacesApi {
  static async overview(): Promise<SearchSpacesOverview> {
    const response = await axiosInstance.get('/search/spaces');
    return response.data;
  }

  /** Replace the models organization admins may pick from; returns what was stored. */
  static async setAllowedModels(models: string[]): Promise<string[]> {
    const response = await axiosInstance.put('/search/allowed-models', { models });
    return response.data;
  }

  /** Every rebuild, copy and tenant move, newest first. `cursor` is the last run's uuid. */
  static async listRuns(cursor?: string | null, limit = 20): Promise<SpaceRunPage> {
    const response = await axiosInstance.get('/search/space-runs', {
      params: { limit, ...(cursor ? { cursor } : {}) },
    });
    return response.data;
  }

  /** Move the personal scope's documents to another model (a tenant move). */
  static async movePersonalScope(modelName: string): Promise<void> {
    await axiosInstance.put('/search/personal-model', { model_name: modelName });
  }

  static async cancelRun(runUuid: string): Promise<void> {
    await axiosInstance.post(`/search/space-runs/${runUuid}/cancel`);
  }

  static async rollbackRun(runUuid: string): Promise<void> {
    await axiosInstance.post(`/search/space-runs/${runUuid}/rollback`);
  }
}

export class OrgSearchModelApi {
  static async get(): Promise<TenantSearchModel> {
    const response = await axiosInstance.get('/org-admin/search-model');
    return response.data;
  }

  static async languageMix(): Promise<LanguageMix> {
    const response = await axiosInstance.get('/org-admin/search-model/language-mix');
    return response.data;
  }

  static async start(modelName: string): Promise<void> {
    await axiosInstance.put('/org-admin/search-model', { model_name: modelName });
  }

  static async cancel(): Promise<void> {
    await axiosInstance.post('/org-admin/search-model/cancel');
  }

  static async rollback(): Promise<void> {
    await axiosInstance.post('/org-admin/search-model/rollback');
  }
}
