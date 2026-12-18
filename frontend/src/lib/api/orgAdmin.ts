import axiosInstance from '$lib/axios';
import type { AuditLogEntry, OrgMediaRevocation } from '$lib/api/admin';
import type {
  InstancePrivacyPolicy,
  PrivacyDecision,
  PurgeAccepted,
  PurgeTarget,
} from '$lib/api/privacy';
import { PURGE_CONFIRM_WORD } from '$lib/api/privacy';
import type { HoldAuthority } from '$lib/types/hold';

/**
 * Organization-scoped takedown (issue #1253): `/org-admin/files/...`.
 *
 * Deliberately NOT part of {@link AdminApi}. That class carries the deployment-wide
 * platform queue, and its `listQuarantinedFiles` comment forbids reusing it for an
 * organization view. These routes only ever return the caller's own organization's
 * files, are 404 unless the `org.takedown` capability is on, and need an organization
 * administrator.
 */

/**
 * Which authority holds a taken-down file. "Platform wins": only the operator can
 * release a `platform` takedown.
 */
export type TakedownOrigin = 'platform' | 'organization';

export interface OrgQuarantinedFile {
  uuid: string;
  filename: string | null;
  title: string | null;
  owner_uuid: string;
  /** A name, or an address only while the owner is still a member. */
  owner_display: string;
  quarantined_at: string | null;
  legal_hold: boolean;
  is_quarantined: boolean;
  takedown_origin: TakedownOrigin;
  /** Computed by the server; never re-derive the authority rules in the UI. */
  can_release: boolean;
  /** Absent (not null) for a file the operator holds. */
  quarantine_reason?: string | null;
  /** Absent (not null) for a file the operator holds. */
  quarantined_by_display?: string | null;
}

/** One keyset page of the organization's takedown queue (`null` cursor: the last page). */
export interface OrgQuarantinedFilesList {
  files: OrgQuarantinedFile[];
  limit: number;
  next_cursor: string | null;
}

export interface OrgTakedownActionResult {
  uuid: string;
  is_quarantined: boolean;
  legal_hold: boolean;
  status: string;
  takedown_origin: TakedownOrigin | null;
  presign_revoked?: boolean | null;
  presign_tag_cleared?: boolean | null;
  media_revocation?: OrgMediaRevocation | null;
}

/** The filters shared by the organization audit list and its export. Empty values are omitted. */
export interface OrgAuditQuery {
  start_date?: string;
  end_date?: string;
  event_type?: string;
  outcome?: string;
  user_uuid?: string;
  resource_type?: string;
  resource_uuid?: string;
}

/**
 * A hold as the administrators who manage it see it (`HoldOut`): an organization's on
 * `/org-admin/holds` (issue #1276), the operator's on `/admin/holds` (`$lib/api/adminHolds`).
 */
export interface OrgHold {
  uuid: string;
  /** Who placed it. Absent on a server older than the operator hold. */
  authority?: HoldAuthority;
  /** The holding organization; null for an operator hold. */
  organization_uuid?: string | null;
  scope: 'file' | 'collection';
  collection_uuid: string | null;
  collection_name: string | null;
  matter_ref: string | null;
  /** Visible to this organization's administrators only. */
  reason: string;
  placed_at: string;
  /** A name, or null once the person is no longer a member. */
  placed_by_display: string | null;
  released_at: string | null;
  released_by_display: string | null;
  release_reason: string | null;
  active: boolean;
  file_count: number;
}

/** A file a hold covers, as listed on the single-hold read. */
export interface OrgHeldFile {
  uuid: string;
  title: string | null;
  filename: string | null;
}

export interface OrgHoldCreate {
  scope: 'file' | 'collection';
  file_uuids?: string[];
  collection_uuid?: string;
  reason: string;
  matter_ref?: string;
}

/**
 * An organization's privacy policy (issue #1280): `GET|PATCH /org-admin/policy`. The scope is
 * always the caller's own organization; the route is 404 unless the `org.defaults` capability
 * is on. `redaction_floor` (issue #1279) is null while the `redaction.policy` capability is off
 * for the request, which is how the panel knows whether to show the floor controls.
 */
export type FloorCategory = 'pii' | 'toxicity' | 'profanity';

/** An organization's redaction floor: it can only ADD to the instance floor. */
interface OrgRedactionFloor {
  forced_categories: FloorCategory[];
  forced_pii_entities: string[];
  forced_custom_words: string[];
  force_toxicity_threshold: number | null;
  force_export_redacted: boolean;
  force_redact_before_llm: boolean;
}

export interface OrgPolicy {
  /** The organization's own switches. */
  voiceprint_matching_enabled: boolean;
  gender_inference_enabled: boolean;
  /** The deployment's switches: one the operator turned off cannot be turned on here. */
  instance: InstancePrivacyPolicy;
  /** What applies once the layers above the organization are counted. */
  effective: {
    voiceprint_matching: PrivacyDecision;
    gender_inference: PrivacyDecision;
  };
  /** Null while the `redaction.policy` capability is off. */
  redaction_floor: OrgRedactionFloor | null;
  updated_at: string | null;
}

export type OrgPolicyChanges = Partial<
  Pick<OrgPolicy, 'voiceprint_matching_enabled' | 'gender_inference_enabled'>
> & { redaction_floor?: Partial<OrgRedactionFloor> };

/** One open scheduled erasure of this organization (`GET /org-admin/gdpr/erasures`). */
export interface ScheduledErasure {
  ledger_uuid: string;
  subject_type: 'org_member' | 'organization';
  subject_user_uuid: string | null;
  requested_at: string;
  scheduled_for: string | null;
  sla_due_at: string;
  status: 'scheduled' | 'cancelled';
  cancelled_at: string | null;
  /** Resolved at read time, only while the requester is still a member; null otherwise. */
  requested_by: string | null;
}

export class OrgAdminApi {
  /** This organization's open scheduled erasures, soonest first. Requesting one stays API-only. */
  static async listScheduledErasures(): Promise<ScheduledErasure[]> {
    const response = await axiosInstance.get('/org-admin/gdpr/erasures');
    return response.data;
  }

  /** Withdraw one before it runs. 409 `already_executing` / `not_cancellable` once it has. */
  static async cancelScheduledErasure(ledgerUuid: string): Promise<ScheduledErasure> {
    const response = await axiosInstance.post(`/org-admin/gdpr/erasures/${ledgerUuid}/cancel`);
    return response.data;
  }

  /** This organization's taken-down files, newest first. */
  static async listQuarantinedFiles(params?: {
    limit?: number;
    cursor?: string | null;
    include_legal_holds?: boolean;
  }): Promise<OrgQuarantinedFilesList> {
    const response = await axiosInstance.get('/org-admin/files/quarantined', {
      params: {
        limit: params?.limit,
        cursor: params?.cursor ?? undefined,
        include_legal_holds: params?.include_legal_holds,
      },
    });
    return response.data;
  }

  /**
   * Take one of this organization's files down. Never places a legal hold. 409
   * `takedown_platform_origin` when the operator already holds the file.
   */
  static async quarantineFile(fileUuid: string, reason: string): Promise<OrgTakedownActionResult> {
    const response = await axiosInstance.post(`/org-admin/files/${fileUuid}/quarantine`, {
      reason,
    });
    return response.data;
  }

  /**
   * Release a file this organization took down. 403 `takedown_platform_origin` when the
   * operator placed the takedown; 409 when the file is not held (already released).
   */
  static async releaseFile(fileUuid: string, reason?: string): Promise<OrgTakedownActionResult> {
    const response = await axiosInstance.post(
      `/org-admin/files/${fileUuid}/release`,
      reason ? { reason } : {}
    );
    return response.data;
  }

  /**
   * This organization's audit events (`GET /org-admin/audit-logs`). Members are given by uuid:
   * a uuid outside the organization is a 403, so the filter is never a probe for who exists.
   */
  static async listAuditLogs(params: OrgAuditQuery & { limit?: number; cursor?: string }): Promise<{
    logs: AuditLogEntry[];
    total: number;
    next_cursor: string | null;
  }> {
    const response = await axiosInstance.get('/org-admin/audit-logs', { params });
    return {
      logs: response.data.logs ?? [],
      total: response.data.total ?? 0,
      next_cursor: response.data.next_cursor ?? null,
    };
  }

  /**
   * Download the same view (`GET /org-admin/audit-logs/export`, up to 10,000 rows). A 404
   * means the deployment withholds the export capability.
   */
  static async exportAuditLogs(format: 'csv' | 'json', params: OrgAuditQuery): Promise<Blob> {
    const response = await axiosInstance.get('/org-admin/audit-logs/export', {
      params: { ...params, format },
      responseType: 'blob',
    });
    return response.data;
  }

  /** This organization's holds, newest first. `active_only` defaults to true on the server. */
  static async listHolds(params?: {
    active_only?: boolean;
    limit?: number;
    cursor?: string | null;
  }): Promise<{ holds: OrgHold[]; next_cursor: string | null }> {
    const response = await axiosInstance.get('/org-admin/holds', {
      params: { ...params, cursor: params?.cursor ?? undefined },
    });
    return { holds: response.data.holds ?? [], next_cursor: response.data.next_cursor ?? null };
  }

  /** One hold with the files it covers (up to 500). 404 for a hold of another organization. */
  static async getHold(holdUuid: string): Promise<OrgHold & { files: OrgHeldFile[] }> {
    const response = await axiosInstance.get(`/org-admin/holds/${holdUuid}`);
    return response.data;
  }

  /**
   * Hold named files, or a whole collection (its files now and every file added later). 404
   * for a file or collection that is not this organization's; 422 for a reason outside 10 to
   * 2,000 characters.
   */
  static async placeHold(body: OrgHoldCreate): Promise<OrgHold> {
    const response = await axiosInstance.post('/org-admin/holds', body);
    return response.data;
  }

  /** Release a hold. 409 when it was already released. */
  static async releaseHold(holdUuid: string, reason: string): Promise<OrgHold> {
    const response = await axiosInstance.post(`/org-admin/holds/${holdUuid}/release`, { reason });
    return response.data;
  }

  /** The caller's organization policy. */
  static async getPolicy(): Promise<OrgPolicy> {
    const response = await axiosInstance.get('/org-admin/policy');
    return response.data;
  }

  /** Partial update; audited server-side with field names only. */
  static async updatePolicy(changes: OrgPolicyChanges): Promise<OrgPolicy> {
    const response = await axiosInstance.patch('/org-admin/policy', changes);
    return response.data;
  }

  /**
   * Irreversibly delete the organization's voiceprints and/or inferred gender, every member's
   * included. 409 `policy_still_enabled` until the target's switch is off for the organization.
   */
  static async purgePolicyData(targets: PurgeTarget[]): Promise<PurgeAccepted> {
    const response = await axiosInstance.post('/org-admin/policy/purge', {
      targets,
      confirm: PURGE_CONFIRM_WORD,
    });
    return response.data;
  }
}
