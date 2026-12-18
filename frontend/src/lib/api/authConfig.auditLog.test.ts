import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('$lib/axios', () => {
  const axiosInstance = { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() };
  return { default: axiosInstance };
});

import axiosInstance from '$lib/axios';
import { AuthConfigApi, AUTH_CONFIG_AUDIT_MAX_LIMIT } from './authConfig';
import { defined } from '$testMocks/defined';

const get = vi.mocked(axiosInstance.get);

/** axios 1.19's generic `params` type no longer collapses to `any` under `vi.mocked` inference. */
function requestParams(callIndex: number): { limit: number; cursor?: string } {
  return defined(get.mock.calls[callIndex])[1]?.params as { limit: number; cursor?: string };
}

describe('AuthConfigApi.getAuditLog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    get.mockResolvedValue({ data: { items: [], limit: 100, next_cursor: null } } as never);
  });

  it('requests the category route with a bounded first page', async () => {
    await AuthConfigApi.getAuditLog('ldap');

    expect(get).toHaveBeenCalledWith('/admin/auth-config/audit/ldap', {
      params: { limit: 100, cursor: undefined },
    });
  });

  it('clamps an over-large page to the server ceiling instead of 422-ing', async () => {
    await AuthConfigApi.getAuditLog('oidc', 100000);

    expect(requestParams(0).limit).toBe(AUTH_CONFIG_AUDIT_MAX_LIMIT);
  });

  it('clamps a non-positive limit', async () => {
    await AuthConfigApi.getAuditLog('pki', 0);

    expect(requestParams(0)).toEqual({ limit: 1, cursor: undefined });
  });

  it('passes the cursor through for the next page', async () => {
    await AuthConfigApi.getAuditLog('session', 50, 'cur-2');

    expect(requestParams(0)).toEqual({ limit: 50, cursor: 'cur-2' });
  });
});
