import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

/*
 * The v0.8.0 voiceprint upgrade: the admin run (`/admin/voiceprint-upgrade`, super_admin to
 * operate, admin to read), the banner every user reads, and the review queue (`/speaker-reviews`).
 * Types come from the generated contract. Percent, ETA, confidence text and the offered actions
 * are computed by the API; callers render them and never recompute.
 */

type Schemas = components['schemas'];

export type VoiceprintUpgradeStatus = Schemas['VoiceprintUpgradeStatus'];
export type VoiceprintUpgradeBanner = Schemas['VoiceprintUpgradeBanner'];
export type SpeakerReviewItem = Schemas['SpeakerReviewItem'];
export type SpeakerReviewPage = Schemas['SpeakerReviewPage'];
export type ResolveReviewResponse = Schemas['ResolveReviewResponse'];
export type ReviewAction = Schemas['ReviewAction'];
export type ReviewReason = Schemas['ReviewReason'];
export type ReviewNote = Schemas['ReviewNote'];

export async function getUpgradeStatus(): Promise<VoiceprintUpgradeStatus> {
  const { data } = await axiosInstance.get<VoiceprintUpgradeStatus>('/admin/voiceprint-upgrade');
  return data;
}

export async function pauseUpgrade(): Promise<VoiceprintUpgradeStatus> {
  const { data } = await axiosInstance.post<VoiceprintUpgradeStatus>(
    '/admin/voiceprint-upgrade/pause'
  );
  return data;
}

export async function resumeUpgrade(): Promise<VoiceprintUpgradeStatus> {
  const { data } = await axiosInstance.post<VoiceprintUpgradeStatus>(
    '/admin/voiceprint-upgrade/resume'
  );
  return data;
}

export async function stopUpgrade(): Promise<VoiceprintUpgradeStatus> {
  const { data } = await axiosInstance.post<VoiceprintUpgradeStatus>(
    '/admin/voiceprint-upgrade/stop'
  );
  return data;
}

export async function setUpgradeThrottle(pct: number): Promise<VoiceprintUpgradeStatus> {
  const { data } = await axiosInstance.put<VoiceprintUpgradeStatus>(
    '/admin/voiceprint-upgrade/throttle',
    { pct }
  );
  return data;
}

/** Links for the streamed CSV exports; the browser downloads them with the session cookie. */
export const UPGRADE_EXPORT_URLS = {
  skipped: '/api/admin/voiceprint-upgrade/export.csv?kind=skipped',
  review: '/api/admin/voiceprint-upgrade/export.csv?kind=review',
} as const;

export async function getUpgradeBanner(): Promise<VoiceprintUpgradeBanner> {
  const { data } = await axiosInstance.get<VoiceprintUpgradeBanner>('/voiceprint-upgrade/banner');
  return data;
}

export async function listSpeakerReviews(cursor?: string | null): Promise<SpeakerReviewPage> {
  const { data } = await axiosInstance.get<SpeakerReviewPage>('/speaker-reviews', {
    params: cursor ? { cursor } : {},
  });
  return data;
}

export async function resolveSpeakerReview(
  reviewUuid: string,
  action: ReviewAction
): Promise<ResolveReviewResponse> {
  const { data } = await axiosInstance.post<ResolveReviewResponse>(
    `/speaker-reviews/${reviewUuid}/resolve`,
    { action }
  );
  return data;
}
