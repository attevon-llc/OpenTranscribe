/**
 * The exports and data-subject-request client (issue #1132): the wire is the contract, so these
 * pin each verb and path per scope. The administrator and the organization administrator have
 * separate literal paths; a swapped one is a 404 under the wrong role.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('$lib/axios', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import axiosInstance from '$lib/axios';
import { PrivacyRightsApi, isExportActive } from './privacyRights';

const get = vi.mocked(axiosInstance.get);
const post = vi.mocked(axiosInstance.post);
const patch = vi.mocked(axiosInstance.patch);

beforeEach(() => {
  vi.clearAllMocks();
  for (const fn of [get, post, patch]) fn.mockResolvedValue({ data: { ok: true } } as never);
});

describe('my exports', () => {
  it('asks for an account export and a profile export', async () => {
    await PrivacyRightsApi.createMyExport('account');
    expect(post).toHaveBeenLastCalledWith('/privacy/me/exports', {
      scope: 'account',
      profile_uuid: undefined,
    });
    await PrivacyRightsApi.createMyExport('profile', 'p-1');
    expect(post).toHaveBeenLastCalledWith('/privacy/me/exports', {
      scope: 'profile',
      profile_uuid: 'p-1',
    });
  });

  it('lists, reads and downloads by uuid', async () => {
    await PrivacyRightsApi.listMyExports('c');
    expect(get).toHaveBeenLastCalledWith('/privacy/me/exports', { params: { cursor: 'c' } });
    await PrivacyRightsApi.getMyExport('e-1');
    expect(get).toHaveBeenLastCalledWith('/privacy/me/exports/e-1');
    await PrivacyRightsApi.downloadMyExport('e-1');
    expect(post).toHaveBeenLastCalledWith('/privacy/me/exports/e-1/download');
  });

  it('knows which statuses are still being built', () => {
    expect(isExportActive('pending')).toBe(true);
    expect(isExportActive('running')).toBe(true);
    expect(['ready', 'failed', 'expired'].some((s) => isExportActive(s as never))).toBe(false);
  });
});

describe('my requests', () => {
  it('creates, lists and cancels', async () => {
    await PrivacyRightsApi.createMyRequest({ kind: 'erasure', password: 'pw' });
    expect(post).toHaveBeenLastCalledWith('/privacy/me/requests', {
      kind: 'erasure',
      password: 'pw',
    });
    await PrivacyRightsApi.listMyRequests();
    expect(get).toHaveBeenLastCalledWith('/privacy/me/requests', { params: { cursor: undefined } });
    await PrivacyRightsApi.cancelMyRequest('r-1');
    expect(post).toHaveBeenLastCalledWith('/privacy/me/requests/r-1/cancel');
  });
});

describe('administrator and organization routes', () => {
  it.each([
    ['admin', '/admin/privacy/requests'],
    ['org', '/org-admin/privacy/requests'],
  ] as const)('lists requests for %s with the filters as query parameters', async (scope, path) => {
    await PrivacyRightsApi.listRequests(scope, { status: 'received', overdue: true });
    expect(get).toHaveBeenLastCalledWith(path, { params: { status: 'received', overdue: true } });
  });

  it.each([
    ['admin', '/admin/privacy/requests'],
    ['org', '/org-admin/privacy/requests'],
  ] as const)('records a request for %s', async (scope, path) => {
    const body = { kind: 'access' as const, subject_reference: 'letter 4' };
    await PrivacyRightsApi.recordRequest(scope, body);
    expect(post).toHaveBeenLastCalledWith(path, body);
  });

  it.each([
    ['admin', '/admin/privacy/requests/r-1'],
    ['org', '/org-admin/privacy/requests/r-1'],
  ] as const)('patches a request for %s', async (scope, path) => {
    await PrivacyRightsApi.patchRequest(scope, 'r-1', { status: 'in_progress' });
    expect(patch).toHaveBeenLastCalledWith(path, { status: 'in_progress' });
  });

  it('exports a person for each scope', async () => {
    await PrivacyRightsApi.createAdminExport({ user_uuid: 'u', scope: 'account' });
    expect(post).toHaveBeenLastCalledWith('/admin/privacy/exports', {
      user_uuid: 'u',
      scope: 'account',
    });
    await PrivacyRightsApi.createOrgExport('u', 'r-1');
    expect(post).toHaveBeenLastCalledWith('/org-admin/privacy/exports', {
      user_uuid: 'u',
      dsr_uuid: 'r-1',
    });
  });
});
