import { describe, it, expect, vi, beforeEach } from 'vitest';

const h = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  approvals: vi.fn(),
  requests: vi.fn(),
}));
vi.mock('$lib/axios', () => ({ default: { get: h.get, post: h.post } }));
vi.mock('$lib/api/userApprovals', () => ({ UserApprovalsApi: { list: h.approvals } }));
vi.mock('$lib/api/supportAccess', () => ({ SupportAccessApi: { listRequests: h.requests } }));

import {
  countPendingApprovals,
  countSupportRequests,
  fetchAdminUsers,
  fetchSystemStats,
  initialSystemStats,
  recoverUserFilesRequest,
} from './adminLoaders';

beforeEach(() => vi.clearAllMocks());

describe('countPendingApprovals', () => {
  it('counts the queue, and counts 0 when the endpoint refuses (no phantom badge)', async () => {
    h.approvals.mockResolvedValue({ items: [{}, {}, {}], limit: 200, next_cursor: null });
    expect(await countPendingApprovals()).toBe(3);
    h.approvals.mockRejectedValue(new Error('403'));
    expect(await countPendingApprovals()).toBe(0);
  });
});

describe('countSupportRequests', () => {
  it('is 0 without asking outside multi-tenant mode', async () => {
    expect(await countSupportRequests(false, true)).toBe(0);
    expect(h.requests).not.toHaveBeenCalled();
  });

  it('adds the organization queue only for an org admin', async () => {
    h.requests.mockResolvedValue({ items: [{}, {}], next_cursor: null });
    expect(await countSupportRequests(true, false)).toBe(2);
    expect(h.requests).toHaveBeenCalledTimes(1);
    expect(h.requests).toHaveBeenCalledWith('workspace', {
      status: 'pending',
      limit: 100,
    });
    h.requests.mockClear();
    expect(await countSupportRequests(true, true)).toBe(4);
    expect(h.requests.mock.calls.map((c) => c[0])).toEqual(['workspace', 'org']);
  });

  it('is 0 when either request fails', async () => {
    h.requests.mockRejectedValue(new Error('x'));
    expect(await countSupportRequests(true, true)).toBe(0);
  });
});

describe('fetchSystemStats', () => {
  it('returns the stats and treats a failed index probe as absent, not as an error', async () => {
    h.get.mockImplementation((url: string) => {
      if (url === '/system/stats') return Promise.resolve({ data: { users: { total: 5 } } });
      if (url === '/search/reindex/status') return Promise.reject(new Error('404'));
      return Promise.resolve({ data: { os: { status: 'green', doc_count: 1 } } });
    });
    expect(await fetchSystemStats()).toEqual({
      stats: { users: { total: 5 } },
      indexStatus: null,
      indexHealth: { os: { status: 'green', doc_count: 1 } },
    });
  });

  it('propagates a failure of the main stats request', async () => {
    h.get.mockImplementation((url: string) =>
      url === '/system/stats' ? Promise.reject(new Error('500')) : Promise.resolve({ data: {} })
    );
    await expect(fetchSystemStats()).rejects.toThrow('500');
  });
});

describe('simple loaders', () => {
  it('follows next_cursor until the server says the list is complete', async () => {
    h.get
      .mockResolvedValueOnce({ data: { items: [{ id: 1 }], limit: 500, next_cursor: 'c-2' } })
      .mockResolvedValueOnce({ data: { items: [{ id: 2 }], limit: 500, next_cursor: null } });

    expect(await fetchAdminUsers()).toEqual([{ id: 1 }, { id: 2 }]);

    expect(h.get).toHaveBeenNthCalledWith(1, '/admin/users', {
      params: { limit: 500, cursor: undefined, q: undefined },
    });
    expect(h.get).toHaveBeenNthCalledWith(2, '/admin/users', {
      params: { limit: 500, cursor: 'c-2', q: undefined },
    });
  });

  it('sends a search to the server as q, trimmed', async () => {
    h.get.mockResolvedValue({ data: { items: [{ id: 3 }], limit: 500, next_cursor: null } });
    expect(await fetchAdminUsers('  ali ')).toEqual([{ id: 3 }]);
    expect(h.get).toHaveBeenCalledWith('/admin/users', {
      params: { limit: 500, cursor: undefined, q: 'ali' },
    });
  });

  it('fetches the admin users list and posts the recovery', async () => {
    h.get.mockResolvedValue({ data: { items: [{ id: 1 }], limit: 500, next_cursor: null } });
    expect(await fetchAdminUsers()).toEqual([{ id: 1 }]);
    h.post.mockResolvedValue({});
    await recoverUserFilesRequest('u-1');
    expect(h.post).toHaveBeenCalledWith('/tasks/system/recover-user-files/u-1');
  });
});

describe('initialSystemStats', () => {
  it('localises the placeholders but keeps the backend N/A sentinel untranslated', () => {
    const stats = initialSystemStats((k) => `T:${k}`);
    expect(stats.system.uptime).toBe('T:common.unknown');
    expect(stats.models.whisper.name).toBe('T:common.notAvailable');
    expect(stats.system.gpus[0]).toMatchObject({ available: false, utilization_percent: 'N/A' });
  });
});
