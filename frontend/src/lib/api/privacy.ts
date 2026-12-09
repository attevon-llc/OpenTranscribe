import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

/**
 * Privacy controls (issue #1280): voiceprint matching and inferred gender.
 *
 * Mirrors `backend/app/schemas/privacy.py`. One restrict-only policy: platform, instance,
 * organization and user layers are ANDed, any layer that is off turns the feature off, and
 * `locked_by` names the highest layer that did. Turning a switch off HIDES data; a purge is the
 * separate, irreversible deletion and the API refuses it (409 `policy_still_enabled`) until the
 * switch is off at the purging layer.
 *
 * The organization routes (`/org-admin/policy`) live on {@link OrgAdminApi}.
 */

/** Every layer a decision can be locked by. `consent` only appears for voiceprint creation. */
export type PrivacyLayer = 'platform' | 'instance' | 'organization' | 'user' | 'consent' | 'file';
/** A file's recorded voiceprint consent: the uploader's claim, never verified by the product. */
export type FileVoiceprintConsentState = 'unspecified' | 'granted' | 'declined';
/** The layers ABOVE a user's own switch, i.e. the ones that can lock it. */
type UserLockLayer = 'platform' | 'instance' | 'organization';
/** What a purge deletes. Named profiles, avatars and people's own assignments are always kept. */
export type PurgeTarget = 'voiceprints' | 'inferred_gender';

/** The literal the API requires in `PurgeRequest.confirm`; the dialog makes the person type it. */
export const PURGE_CONFIRM_WORD = 'PURGE';

/** The literal the API requires to withdraw a profile's consent; the dialog makes the person type it. */
export const WITHDRAW_CONFIRM_WORD = 'WITHDRAW';

type Schemas = components['schemas'];

// Wire types come from the contract (`generated/openapi.d.ts`), never a hand-written mirror.
export type PrivacyPolicyAdmin = Schemas['PrivacyPolicyAdmin'];
export type PrivacySettings = Schemas['PrivacySettingsOut'];
export type PrivacySettingsUpdate = Schemas['PrivacySettingsUpdate'];
export type LinkedPrivacySettings = Schemas['LinkedPrivacySettingsOut'];
export type PresetOut = Schemas['PresetOut'];
export type PresetName = PresetOut['name'];
export type PresetApplyResult = Schemas['PresetApplyResult'];
export type NoticeOut = Schemas['NoticeOut'];
export type ProfileConsent = Schemas['ProfileConsentOut'];
export type ProfileConsentGrant = Schemas['ProfileConsentGrantIn'];
export type ConsentRecord = Schemas['ConsentRecordOut'];
export type ProfileConsentPage = Schemas['ProfileConsentPage'];
export type ProfileConsentRow = Schemas['ProfileConsentRow'];
export type MyConsentSummary = Schemas['MyConsentSummaryOut'];
export type WithdrawAccepted = Schemas['WithdrawConsentAccepted'];
export type ProfileRestriction = Schemas['ProfileRestriction'];
export type ConsentState = ProfileConsent['state'];

export interface ConsentListQuery {
  state?: ConsentState;
  cursor?: string;
  limit?: number;
}

export interface PrivacyDecision {
  enabled: boolean;
  /** Null exactly when `enabled` is true. */
  locked_by: PrivacyLayer | null;
}

/** `GET /privacy/effective`: the policy as it applies to one file or to the caller. */
export interface EffectivePrivacy {
  organization_uuid: string | null;
  voiceprint_matching: PrivacyDecision;
  gender_inference: PrivacyDecision;
}

/** The instance layer (`GET|PUT /admin/privacy-policy`). Both default on. */
export interface InstancePrivacyPolicy {
  voiceprint_matching_enabled: boolean;
  gender_inference_enabled: boolean;
  /** When on, a file is opted out of voiceprints unless its uploader recorded `granted`. Default off. */
  voiceprint_upload_consent_required: boolean;
}

/** `PATCH /files/{uuid}/voiceprint-consent`. */
export interface FileVoiceprintConsentResult {
  state: FileVoiceprintConsentState;
  previous_state: FileVoiceprintConsentState;
  changed: boolean;
  /** Set when voiceprints are being deleted; poll {@link PrivacyApi.getPurgeStatus}. */
  purge_task_id: string | null;
  reprocess_to_create_voiceprints: boolean;
}

/** `GET|PUT /privacy/me`: the caller's own voiceprint switch. */
export interface UserPrivacyPolicy {
  voiceprint_matching_enabled: boolean;
  /** The layer above the caller that has it off for the active scope; the switch is then locked. */
  locked_by: UserLockLayer | null;
}

export interface PurgeAccepted {
  task_id: string;
}

export type PurgeState = 'pending' | 'in_progress' | 'completed' | 'failed' | 'skipped';

/** Counts grouped per store: `postgres` (database rows) and `opensearch` (documents). */
type PurgeCounts = Record<string, Record<string, number>>;

/** Where an administrator reads the purge back: one audit event per target, same task id. */
interface PurgeAuditRef {
  event_type: string;
  task_id: string;
}

/**
 * `GET /privacy/purge/{task_id}`: counts only, never a name.
 *
 * `residual` is what the latest pass measured in the purged scope afterwards: every value must be
 * 0, and a purge that left something is `failed`, never `completed`. `residual_unverified` names
 * the measures that could not be taken; those are unknown, not zero.
 */
export interface PurgeStatus {
  task_id: string;
  status: PurgeState;
  counts: PurgeCounts | null;
  residual: Record<string, number> | null;
  residual_ok: boolean | null;
  residual_unverified: string[];
  audit: PurgeAuditRef[];
  /**
   * Why a purge ended without finishing: `files_protected` = every recording was held or taken
   * down; `interrupted` = the worker died between passes and the re-verify task gave up, so
   * the admin should run the purge again.
   */
  reason?: string | null;
}

/** The abort code for a purge whose every recording is under a legal hold or has been taken down. */
export const PURGE_REASON_FILES_PROTECTED = 'files_protected';

/** The abort code for a purge whose worker died before its second pass; running it again is safe. */
export const PURGE_REASON_INTERRUPTED = 'interrupted';

export type PurgeScope = 'personal' | 'all';

export function isTerminalPurgeState(state: PurgeState): boolean {
  return state === 'completed' || state === 'failed' || state === 'skipped';
}

export class PrivacyApi {
  /** The policy for a file the caller can see, or for the caller in the active organization. */
  static async getEffective(fileUuid?: string): Promise<EffectivePrivacy> {
    const response = await axiosInstance.get('/privacy/effective', {
      params: fileUuid ? { file_uuid: fileUuid } : undefined,
    });
    return response.data;
  }

  static async getMine(): Promise<UserPrivacyPolicy> {
    const response = await axiosInstance.get('/privacy/me');
    return response.data;
  }

  /** 409 `policy_locked` while a layer above the user has voiceprint matching off. */
  static async setMine(voiceprintMatchingEnabled: boolean): Promise<UserPrivacyPolicy> {
    const response = await axiosInstance.put('/privacy/me', {
      voiceprint_matching_enabled: voiceprintMatchingEnabled,
    });
    return response.data;
  }

  /** Irreversibly delete the caller's own data in the active scope. 202. */
  static async purgeMine(targets: PurgeTarget[]): Promise<PurgeAccepted> {
    const response = await axiosInstance.post('/privacy/me/purge', {
      targets,
      confirm: PURGE_CONFIRM_WORD,
    });
    return response.data;
  }

  /** Readable only by the person who started the purge; anyone else's id is a 404. */
  static async getPurgeStatus(taskId: string): Promise<PurgeStatus> {
    const response = await axiosInstance.get(`/privacy/purge/${encodeURIComponent(taskId)}`);
    return response.data;
  }

  /** Owner only. `declined` also queues deletion of the file's existing voiceprints. */
  static async setFileVoiceprintConsent(
    fileUuid: string,
    state: 'granted' | 'declined'
  ): Promise<FileVoiceprintConsentResult> {
    const response = await axiosInstance.patch(
      `/files/${encodeURIComponent(fileUuid)}/voiceprint-consent`,
      { state }
    );
    return response.data;
  }

  /** The instance layer (super_admin). */
  static async getInstance(): Promise<InstancePrivacyPolicy> {
    const response = await axiosInstance.get('/admin/privacy-policy');
    return response.data;
  }

  /** Partial update of the instance layer (super_admin). */
  static async updateInstance(
    changes: Partial<InstancePrivacyPolicy>
  ): Promise<InstancePrivacyPolicy> {
    const response = await axiosInstance.put('/admin/privacy-policy', changes);
    return response.data;
  }

  /**
   * Instance-wide purge (super_admin). `all` also deletes every tenant's data and is refused with
   * 403 `purge_scope_not_allowed` in a multi-tenant deployment.
   */
  static async purgeInstance(scope: PurgeScope, targets: PurgeTarget[]): Promise<PurgeAccepted> {
    const response = await axiosInstance.post('/admin/privacy-policy/purge', {
      scope,
      targets,
      confirm: PURGE_CONFIRM_WORD,
    });
    return response.data;
  }

  /** The instance switches plus every privacy setting, the linked ones and the last preset (super_admin). */
  static async getPolicy(): Promise<PrivacyPolicyAdmin> {
    const response = await axiosInstance.get('/admin/privacy-policy');
    return response.data;
  }

  /** Write privacy settings; 422 `out_of_range`, 409 `bound_by_platform` come back as `detail.code`. */
  static async updatePolicy(settings: PrivacySettingsUpdate): Promise<PrivacyPolicyAdmin> {
    const response = await axiosInstance.put('/admin/privacy-policy', { settings });
    return response.data;
  }

  /** Every preset with the diff applying it would make right now. */
  static async listPresets(): Promise<PresetOut[]> {
    const response = await axiosInstance.get('/admin/privacy-policy/presets');
    return response.data;
  }

  /** Apply a previewed preset; 409 `preset_diff_changed` means a setting moved since the preview. */
  static async applyPreset(
    name: PresetName,
    expectedDiffSha256: string
  ): Promise<PresetApplyResult> {
    const response = await axiosInstance.post(
      `/admin/privacy-policy/presets/${encodeURIComponent(name)}/apply`,
      { confirm: true, expected_diff_sha256: expectedDiffSha256 }
    );
    return response.data;
  }

  /** The consent notices in force (the operator's text where set, else the shipped template). */
  static async listNotices(): Promise<NoticeOut[]> {
    const response = await axiosInstance.get('/privacy/notices');
    return response.data;
  }

  /** Replace a notice with the operator's own text; 409 `version_exists` for a reused version. */
  static async setNotice(key: string, version: string, markdown: string): Promise<NoticeOut> {
    const response = await axiosInstance.put(`/admin/privacy-notices/${encodeURIComponent(key)}`, {
      version,
      markdown,
    });
    return response.data;
  }

  /** Back to the shipped template. */
  static async clearNotice(key: string): Promise<void> {
    await axiosInstance.delete(`/admin/privacy-notices/${encodeURIComponent(key)}`);
  }

  /** A profile's consent state and history (owner, organization admin or super_admin). */
  static async getProfileConsent(profileUuid: string): Promise<ProfileConsent> {
    const response = await axiosInstance.get(
      `/privacy/consent/profiles/${encodeURIComponent(profileUuid)}`
    );
    return response.data;
  }

  /** Record a consent against the notice the person saw; 409 `consent_notice_outdated` = refetch. */
  static async grantProfileConsent(
    profileUuid: string,
    body: ProfileConsentGrant
  ): Promise<ConsentRecord> {
    const response = await axiosInstance.post(
      `/privacy/consent/profiles/${encodeURIComponent(profileUuid)}/grant`,
      body
    );
    return response.data;
  }

  /** Withdraw a profile's consent and delete its voiceprints. 503 = saved, purge not queued: repeat. */
  static async withdrawProfileConsent(profileUuid: string): Promise<WithdrawAccepted> {
    const response = await axiosInstance.post(
      `/privacy/profiles/${encodeURIComponent(profileUuid)}/withdraw-consent`,
      { confirm: WITHDRAW_CONFIRM_WORD }
    );
    return response.data;
  }

  /** Keep a profile but stop matching against it and updating it. */
  static async setProfileRestriction(
    profileUuid: string,
    restricted: boolean
  ): Promise<ProfileRestriction> {
    const response = await axiosInstance.put(
      `/privacy/profiles/${encodeURIComponent(profileUuid)}/restriction`,
      { restricted }
    );
    return response.data;
  }

  /** The caller's own consent counts and a page of their profiles. */
  static async getMyConsent(): Promise<MyConsentSummary> {
    const response = await axiosInstance.get('/privacy/consent/me');
    return response.data;
  }

  /** The consent overview: every profile (super_admin). */
  static async listConsentAdmin(query: ConsentListQuery): Promise<ProfileConsentPage> {
    const response = await axiosInstance.get('/admin/privacy/consent', { params: query });
    return response.data;
  }

  /** The consent overview limited to the caller's organization (capability `org.defaults`). */
  static async listConsentOrg(query: ConsentListQuery): Promise<ProfileConsentPage> {
    const response = await axiosInstance.get('/org-admin/privacy/consent', { params: query });
    return response.data;
  }
}
