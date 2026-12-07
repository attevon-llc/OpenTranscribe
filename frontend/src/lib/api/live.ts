/**
 * Live transcription session API (`/api/live/*`, plan 3.2): mint a session and token, read a
 * session, list the engines the selector offers. Audio never goes through here; it goes over the
 * WebSocket at `ws_url` (see `$lib/live/wsClient`).
 *
 * The wire types are aliases of the generated OpenAPI schemas, so `api-types-current` keeps them
 * honest like every other client in this folder.
 */
import axios from 'axios';
import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

type Schemas = components['schemas'];

export type LiveSessionCreate = Schemas['LiveSessionCreate'];
export type LiveTokenResponse = Schemas['LiveTokenResponse'];
/** `ws_url` is the same-origin path of the engine's socket: `/engine/<engine_id>/v1/live`. */
export type LiveSessionCreated = Schemas['LiveSessionCreated'];
export type LiveSessionStatus = Schemas['LiveSessionStatus'];
export type LiveEngineInfo = Schemas['LiveEngineInfo'];
export type LiveEngineName = LiveEngineInfo['engine'];
export type LiveEngineChoice = LiveSessionCreate['engine'];
export type VoiceprintConsent = LiveSessionCreate['voiceprint_consent'];

/** Why a live call was refused, in the terms the page needs to show. */
export interface LiveApiFailure {
  status: number | null;
  /** The backend's machine code (`detail.code`), when it sent one. */
  code: string | null;
  message: string | null;
  /** From `Retry-After` on a 503: seconds until a slot may be free. */
  retryAfterS: number | null;
}

export function describeLiveFailure(error: unknown): LiveApiFailure {
  if (!axios.isAxiosError(error)) {
    return { status: null, code: null, message: null, retryAfterS: null };
  }
  const detail = error.response?.data?.detail;
  const retry = Number(error.response?.headers?.['retry-after']);
  return {
    status: error.response?.status ?? null,
    code: typeof detail?.code === 'string' ? detail.code : null,
    message: typeof detail?.message === 'string' ? detail.message : null,
    retryAfterS: Number.isFinite(retry) ? retry : null,
  };
}

export class LiveApi {
  static async createSession(body: LiveSessionCreate): Promise<LiveSessionCreated> {
    const response = await axiosInstance.post('/live/sessions', body);
    return response.data;
  }

  static async reissueToken(sessionUuid: string): Promise<LiveTokenResponse> {
    const response = await axiosInstance.post(`/live/sessions/${sessionUuid}/token`);
    return response.data;
  }

  static async getSession(sessionUuid: string): Promise<LiveSessionStatus> {
    const response = await axiosInstance.get(`/live/sessions/${sessionUuid}`);
    return response.data;
  }

  static async listEngines(): Promise<LiveEngineInfo[]> {
    const response = await axiosInstance.get('/live/engines');
    return response.data;
  }

  static async recoverSession(sessionUuid: string, backup: Blob): Promise<{ file_uuid: string }> {
    const form = new FormData();
    form.append('file', backup, 'live-backup.webm');
    const response = await axiosInstance.post(`/live/sessions/${sessionUuid}/recover`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    return response.data;
  }

  /** `status` of the file a live session saved; `completed` once the batch refinement is done. */
  static async fileStatus(fileUuid: string): Promise<string> {
    const response = await axiosInstance.get(`/files/${fileUuid}`);
    return response.data.status;
  }
}
