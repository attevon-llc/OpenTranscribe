/**
 * `serviceTokens.ts` (`ServiceAccountsApi`): the paths, the paging cursor, and that only
 * create/rotate hand back a plaintext token.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockInstance = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: mockInstance }));

import { ServiceAccountsApi } from './serviceTokens';

beforeEach(() => {
  vi.clearAllMocks();
});

describe('accounts', () => {
  it('lists with no params on the first page and the cursor afterwards', async () => {
    mockInstance.get.mockResolvedValue({ data: { items: [], next_cursor: null } });
    const first = await ServiceAccountsApi.list();
    expect(first.next_cursor).toBeNull();
    expect(mockInstance.get).toHaveBeenLastCalledWith('/admin/service-accounts', {
      params: undefined,
    });
    await ServiceAccountsApi.list('abc');
    expect(mockInstance.get).toHaveBeenLastCalledWith('/admin/service-accounts', {
      params: { cursor: 'abc' },
    });
  });

  it('creates an account from a name', async () => {
    mockInstance.post.mockResolvedValue({ data: { uuid: 'a1', name: 'ci' } });
    const account = await ServiceAccountsApi.create('ci');
    expect(mockInstance.post).toHaveBeenCalledWith('/admin/service-accounts', { name: 'ci' });
    expect(account.uuid).toBe('a1');
  });
});

describe('tokens', () => {
  it('lists one account tokens', async () => {
    mockInstance.get.mockResolvedValue({ data: { items: [], next_cursor: null } });
    const page = await ServiceAccountsApi.listTokens('a1', 'c9');
    expect(page.items).toEqual([]);
    expect(mockInstance.get).toHaveBeenCalledWith('/admin/service-accounts/a1/tokens', {
      params: { cursor: 'c9' },
    });
  });

  it('create returns the plaintext token alongside the row', async () => {
    mockInstance.post.mockResolvedValue({ data: { uuid: 't1', token: 'otst_x' } });
    const created = await ServiceAccountsApi.createToken('a1', {
      name: 'n',
      scopes: ['media:read'],
    });
    expect(mockInstance.post).toHaveBeenCalledWith('/admin/service-accounts/a1/tokens', {
      name: 'n',
      scopes: ['media:read'],
    });
    expect(created.token).toBe('otst_x');
  });

  it('rotate posts the grace period to the rotate path', async () => {
    mockInstance.post.mockResolvedValue({ data: { uuid: 't2', token: 'otst_y' } });
    const rotated = await ServiceAccountsApi.rotateToken('a1', 't1', { grace_period_hours: 0 });
    expect(rotated.token).toBe('otst_y');
    expect(mockInstance.post).toHaveBeenCalledWith('/admin/service-accounts/a1/tokens/t1/rotate', {
      grace_period_hours: 0,
    });
  });

  it('revoke returns the post-revocation row', async () => {
    mockInstance.delete.mockResolvedValue({ data: { uuid: 't1', display_status: 'revoked' } });
    const row = await ServiceAccountsApi.revokeToken('a1', 't1');
    expect(mockInstance.delete).toHaveBeenCalledWith('/admin/service-accounts/a1/tokens/t1');
    expect(row.display_status).toBe('revoked');
  });
});
