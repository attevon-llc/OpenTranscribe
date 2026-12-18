import { describe, it, expect, vi, beforeEach } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('$lib/axios', () => ({ default: { get } }));

import { listRegistrySettings } from './registrySettings';

beforeEach(() => vi.clearAllMocks());

describe('listRegistrySettings', () => {
  it('reads the registry route and returns its items', async () => {
    get.mockResolvedValue({ data: { items: [{ env_name: 'LDAP_SERVER', source: 'env' }] } });
    expect(await listRegistrySettings()).toEqual([{ env_name: 'LDAP_SERVER', source: 'env' }]);
    expect(get).toHaveBeenCalledWith('/admin/settings/registry');
  });
});
