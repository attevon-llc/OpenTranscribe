import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

/**
 * Exports and data subject requests (issues #1132, #796). The wire types are the contract's
 * (`generated/openapi.d.ts`); the server decides every status, deadline and refusal.
 *
 * The person's own routes live under `/privacy/me`; a super administrator's under
 * `/admin/privacy`; an organization administrator's under `/org-admin/privacy` (capability
 * `org.defaults`, limited to the organization). Paths are literal per scope on purpose: the
 * route-has-a-caller scanner reads them.
 */

type Schemas = components['schemas'];

export type ExportOut = Schemas['ExportOut'];
export type ExportPage = Schemas['ExportPage'];
export type ExportDownload = Schemas['ExportDownload'];
export type ExportStatus = ExportOut['status'];
export type ExportScope = Schemas['ExportCreate']['scope'];
export type AdminExportCreate = Schemas['AdminExportCreate'];
export type DsrOut = Schemas['DsrOut'];
export type DsrPage = Schemas['DsrPage'];
export type DsrKind = DsrOut['kind'];
export type DsrStatus = DsrOut['status'];
export type DsrCreate = Schemas['DsrCreate'];
export type AdminDsrCreate = Schemas['AdminDsrCreate'];
export type DsrPatch = Schemas['DsrPatch'];

/** Who is asking: the instance's super administrator, or an organization's administrator. */
export type RightsScope = 'admin' | 'org';

export interface DsrListQuery {
  status?: DsrStatus;
  kind?: DsrKind;
  overdue?: boolean;
  cursor?: string;
  limit?: number;
}

/** A status the request can no longer leave. */
export const DSR_CLOSED: readonly DsrStatus[] = ['completed', 'rejected', 'cancelled'];

/** An export that is still being built, so a screen keeps polling it. */
export function isExportActive(status: ExportStatus): boolean {
  return status === 'pending' || status === 'running';
}

export class PrivacyRightsApi {
  /** Ask for an export of the caller's own data; an active export of the same scope is returned instead. */
  static async createMyExport(scope: ExportScope, profileUuid?: string): Promise<ExportOut> {
    const response = await axiosInstance.post('/privacy/me/exports', {
      scope,
      profile_uuid: profileUuid,
    });
    return response.data;
  }

  static async listMyExports(cursor?: string): Promise<ExportPage> {
    const response = await axiosInstance.get('/privacy/me/exports', { params: { cursor } });
    return response.data;
  }

  static async getMyExport(exportUuid: string): Promise<ExportOut> {
    const response = await axiosInstance.get(
      `/privacy/me/exports/${encodeURIComponent(exportUuid)}`
    );
    return response.data;
  }

  /** A short-lived link to the archive; 409 `export_not_ready` until the export is `ready`. */
  static async downloadMyExport(exportUuid: string): Promise<ExportDownload> {
    const response = await axiosInstance.post(
      `/privacy/me/exports/${encodeURIComponent(exportUuid)}/download`
    );
    return response.data;
  }

  /** A super administrator exports a person's data, optionally to answer a request. */
  static async createAdminExport(body: AdminExportCreate): Promise<ExportOut> {
    const response = await axiosInstance.post('/admin/privacy/exports', body);
    return response.data;
  }

  /** An organization administrator exports a member's rows stamped with the organization. */
  static async createOrgExport(userUuid: string, dsrUuid?: string): Promise<ExportOut> {
    const response = await axiosInstance.post('/org-admin/privacy/exports', {
      user_uuid: userUuid,
      dsr_uuid: dsrUuid,
    });
    return response.data;
  }

  /** The caller's own request. An `erasure` may carry a password or MFA code (403 `reauth_required`). */
  static async createMyRequest(body: DsrCreate): Promise<DsrOut> {
    const response = await axiosInstance.post('/privacy/me/requests', body);
    return response.data;
  }

  static async listMyRequests(cursor?: string): Promise<DsrPage> {
    const response = await axiosInstance.get('/privacy/me/requests', { params: { cursor } });
    return response.data;
  }

  static async cancelMyRequest(requestUuid: string): Promise<DsrOut> {
    const response = await axiosInstance.post(
      `/privacy/me/requests/${encodeURIComponent(requestUuid)}/cancel`
    );
    return response.data;
  }

  static async listRequests(scope: RightsScope, query: DsrListQuery): Promise<DsrPage> {
    const response =
      scope === 'admin'
        ? await axiosInstance.get('/admin/privacy/requests', { params: query })
        : await axiosInstance.get('/org-admin/privacy/requests', { params: query });
    return response.data;
  }

  /** Record a request that arrived outside the app (mail, phone, in person). */
  static async recordRequest(scope: RightsScope, body: AdminDsrCreate): Promise<DsrOut> {
    const response =
      scope === 'admin'
        ? await axiosInstance.post('/admin/privacy/requests', body)
        : await axiosInstance.post('/org-admin/privacy/requests', body);
    return response.data;
  }

  /** Move, extend or link a request (409 `not_open`, `already_extended`, `link_mismatch`). */
  static async patchRequest(
    scope: RightsScope,
    requestUuid: string,
    body: DsrPatch
  ): Promise<DsrOut> {
    const id = encodeURIComponent(requestUuid);
    const response =
      scope === 'admin'
        ? await axiosInstance.patch(`/admin/privacy/requests/${id}`, body)
        : await axiosInstance.patch(`/org-admin/privacy/requests/${id}`, body);
    return response.data;
  }
}
