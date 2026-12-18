/**
 * API client for speaker clustering operations
 */
import axiosInstance from '$lib/axios';
import { fetchAllPages, type CursorPage } from '$lib/paging/cursorPages';
import type { components } from '$lib/api/generated/openapi';
import type {
  SpeakerCluster,
  SpeakerClusterDetail,
  SpeakerInboxItem,
  PaginatedResponse,
  BatchVerifyResponse,
  ReclusterResponse,
  OutlierAnalysisResponse,
  SpeakerProfile,
} from '$lib/types/speakerCluster';
import type { MergeSpeakersResponse } from '$lib/types/speaker';

export type ProfileDeleteAccepted = components['schemas']['ProfileDeleteAccepted'];

/**
 * How long a UI shows "propagating" after a speaker rename before giving up on
 * ever seeing the `speaker_rename_propagation` WebSocket completion event
 * (`$stores/websocket/websocket`) — e.g. a stopped worker must not leave the indicator
 * stuck forever. Shared by `routes/speakers/+page.svelte` and
 * `components/transcript/SpeakerEditorPanel.svelte`, the two surfaces that
 * trigger a rename (cluster label edit, promote-to-profile, accept inbox
 * suggestion, transcript speaker edit).
 */
export const RENAME_PROPAGATION_TIMEOUT_MS = 20000;

/** One keyset page of clusters; `cursor` is the previous page's `next_cursor` (`null`: first). */
export async function listClusters(
  cursor: string | null = null,
  perPage = 20,
  search?: string,
  hasLabel?: boolean
): Promise<PaginatedResponse<SpeakerCluster>> {
  const params: Record<string, string | number | boolean> = { per_page: perPage };
  if (cursor) params.cursor = cursor;
  if (search) params.search = search;
  if (hasLabel !== undefined) params.has_label = hasLabel;
  const response = await axiosInstance.get('/speaker-clusters', { params });
  return response.data;
}

export async function getClusterDetail(uuid: string): Promise<SpeakerClusterDetail> {
  const response = await axiosInstance.get(`/speaker-clusters/${uuid}`);
  return response.data;
}

export async function updateCluster(
  uuid: string,
  data: { label?: string; description?: string }
): Promise<SpeakerCluster> {
  const response = await axiosInstance.put(`/speaker-clusters/${uuid}`, data);
  return response.data;
}

export async function deleteCluster(uuid: string): Promise<void> {
  await axiosInstance.delete(`/speaker-clusters/${uuid}`);
}

export async function mergeClusters(
  sourceUuid: string,
  targetUuid: string
): Promise<SpeakerCluster & { blocked_speaker_uuids?: string[] }> {
  const response = await axiosInstance.post(`/speaker-clusters/${sourceUuid}/merge/${targetUuid}`);
  return response.data;
}

export async function splitCluster(uuid: string, speakerUuids: string[]): Promise<SpeakerCluster> {
  const response = await axiosInstance.post(`/speaker-clusters/${uuid}/split`, {
    speaker_uuids: speakerUuids,
  });
  return response.data;
}

export async function promoteCluster(
  uuid: string,
  name: string,
  description?: string
): Promise<{ profile_uuid: string; profile_name: string; message: string }> {
  const response = await axiosInstance.post(`/speaker-clusters/${uuid}/promote`, {
    name,
    description,
  });
  return response.data;
}

export async function triggerRecluster(
  force = false,
  threshold?: number
): Promise<ReclusterResponse> {
  const response = await axiosInstance.post('/speaker-clusters/recluster', {
    force,
    threshold,
  });
  return response.data;
}

/** One keyset page of the inbox; `cursor` is the previous page's `next_cursor` (`null`: first). */
export async function getUnverifiedSpeakers(
  cursor: string | null = null,
  perPage = 20
): Promise<PaginatedResponse<SpeakerInboxItem>> {
  const response = await axiosInstance.get('/speaker-clusters/unverified/inbox', {
    params: { per_page: perPage, ...(cursor ? { cursor } : {}) },
  });
  return response.data;
}

/**
 * Accept / assign / name / skip speakers in one request.
 *
 * A speaker the user earlier unassigned from (or rejected) the identity being applied is
 * skipped and listed in `blocked_speaker_uuids`. `overrideUnassignment` lifts that
 * correction and is only accepted for exactly ONE speaker (the backend answers 422
 * otherwise): it is the per-speaker, deliberate "this unassignment was wrong" action.
 */
export async function batchVerifySpeakers(
  speakerUuids: string[],
  action: 'accept' | 'assign' | 'name' | 'skip',
  profileUuid?: string,
  displayName?: string,
  overrideUnassignment = false
): Promise<BatchVerifyResponse> {
  const response = await axiosInstance.post('/speaker-clusters/batch-verify', {
    speaker_uuids: speakerUuids,
    action,
    profile_uuid: profileUuid,
    display_name: displayName,
    override_unassignment: overrideUnassignment,
  });
  return response.data;
}

export interface SpeakerMediaPreviewData {
  speaker_uuid: string;
  speaker_name: string;
  file_uuid: string;
  file_name: string;
  title: string;
  content_type: string;
  start_time: number;
  end_time: number;
  media_url: string | null;
}

export async function getSpeakerMediaPreview(
  speakerUuid: string
): Promise<SpeakerMediaPreviewData> {
  const response = await axiosInstance.get(
    `/speaker-clusters/speakers/${speakerUuid}/media-preview`
  );
  return response.data;
}

export async function updateProfile(
  uuid: string,
  data: { name?: string; description?: string }
): Promise<SpeakerProfile> {
  const params = new URLSearchParams();
  if (data.name) params.set('name', data.name);
  if (data.description !== undefined) params.set('description', data.description);
  const response = await axiosInstance.put(
    `/speaker-profiles/profiles/${uuid}?${params.toString()}`
  );
  return response.data;
}

/**
 * Delete a profile. The server answers 202 with the purge task that removes every copy of the
 * voiceprints (read the report with `PrivacyApi.getPurgeStatus`); 503 means nothing changed (an
 * avatar object could not be deleted) and a repeat is safe, 409 means a speaker of the profile is
 * on a recording under a legal hold.
 */
export async function deleteProfile(uuid: string): Promise<ProfileDeleteAccepted> {
  const response = await axiosInstance.delete(`/speaker-profiles/profiles/${uuid}`);
  return response.data;
}

/**
 * Merge a source speaker into a target speaker
 * @param sourceUuid - UUID of the speaker to merge (will be deleted)
 * @param targetUuid - UUID of the speaker to keep (will receive all segments)
 * @returns Updated target speaker
 */
export async function mergeSpeakers(
  sourceUuid: string,
  targetUuid: string
): Promise<MergeSpeakersResponse> {
  const response = await axiosInstance.post(`/speakers/${sourceUuid}/merge/${targetUuid}`);
  return response.data;
}

/** Every profile the caller may see: walks the keyset pages of the profile list. */
export async function listProfiles(): Promise<
  import('$lib/types/speakerCluster').SpeakerProfile[]
> {
  return fetchAllPages(async (cursor) => {
    const response = await axiosInstance.get<
      CursorPage<import('$lib/types/speakerCluster').SpeakerProfile>
    >('/speaker-profiles/profiles', { params: { limit: 100, ...(cursor ? { cursor } : {}) } });
    return response.data;
  });
}

export async function uploadProfileAvatar(
  profileUuid: string,
  file: File
): Promise<{ uuid: string; avatar_url: string }> {
  const formData = new FormData();
  formData.append('file', file);
  const response = await axiosInstance.post(
    `/speaker-profiles/profiles/${profileUuid}/avatar`,
    formData,
    { headers: { 'Content-Type': 'multipart/form-data' } }
  );
  return response.data;
}

export async function deleteProfileAvatar(profileUuid: string): Promise<void> {
  await axiosInstance.delete(`/speaker-profiles/profiles/${profileUuid}/avatar`);
}

export async function analyzeClusterOutliers(
  clusterUuid: string
): Promise<OutlierAnalysisResponse> {
  const response = await axiosInstance.post(`/speaker-clusters/${clusterUuid}/analyze-outliers`);
  return response.data;
}

export async function unassignSpeakers(
  clusterUuid: string,
  speakerUuids: string[],
  blacklist = true
): Promise<{ unassigned_count: number; message: string }> {
  const response = await axiosInstance.post(`/speaker-clusters/${clusterUuid}/unassign`, {
    speaker_uuids: speakerUuids,
    blacklist,
  });
  return response.data;
}

export async function confirmProfileGender(
  profileUuid: string,
  gender: string
): Promise<{ profile_uuid: string; predicted_gender: string; updated_count: number }> {
  const response = await axiosInstance.post(
    `/speaker-profiles/profiles/${profileUuid}/confirm-gender?gender=${encodeURIComponent(gender)}`
  );
  return response.data;
}
