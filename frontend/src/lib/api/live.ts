/**
 * Live transcription session API (`/api/live/*`, plan 3.2): mint a session and token, read a
 * session, list the engines the selector offers. Audio never goes through here; it goes over the
 * WebSocket at `ws_url` (see `$lib/live/wsClient`).
 *
 * The wire types mirror `backend/app/schemas/live.py`. They are written here only until the
 * lane that adds those routes to `backend/openapi.json` is merged; then they become aliases of
 * `components['schemas']['LiveSessionCreate' | 'LiveSessionCreated' | ...]` like every other
 * client in this folder, and `api-types-current` keeps them honest.
 */
import axios from 'axios';
import axiosInstance from '$lib/axios';

export type LiveEngineName = 'nvidia_streaming' | 'parakeet' | 'whisper';
export type LiveEngineChoice = 'auto' | LiveEngineName;
export type VoiceprintConsent = 'granted' | 'declined' | 'unset';

export interface LiveSessionCreate {
  title?: string | null;
  /** `auto` or a language code. */
  language: string;
  engine: LiveEngineChoice;
  voiceprint_consent: VoiceprintConsent;
  collection_uuids?: string[];
}

export interface LiveTokenResponse {
  token: string;
  token_expires_at: string;
}

export interface LiveSessionCreated extends LiveTokenResponse {
  session_uuid: string;
  file_uuid: string;
  /** Same-origin path of the engine's socket: `/engine/<engine_id>/v1/live`. */
  ws_url: string;
  subprotocol: 'ot-live.v1';
  engine_id: string;
  engines_available: LiveEngineName[];
  identity_display: 'name_unconfirmed' | 'suggestion_only';
  captions: 'live' | 'after_session';
  max_duration_s: number;
}

export interface LiveSessionStatus {
  state: 'minted' | 'open' | 'ending' | 'ended' | 'abandoned' | 'recovered';
  end_reason: string | null;
  file_uuid: string;
  duration_s: number | null;
}

export interface LiveEngineInfo {
  engine: LiveEngineName;
  installed: boolean;
  licence_accepted: boolean;
  languages: string[];
  latency_class: 'low' | 'medium' | 'high';
  capacity_free: number;
}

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
