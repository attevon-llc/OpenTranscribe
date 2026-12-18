import { describe, it, expect, vi, beforeEach } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const put = vi.hoisted(() => vi.fn());
const del = vi.hoisted(() => vi.fn());
vi.mock('$lib/axios', () => ({ default: { get, put, delete: del } }));

import {
  removeRegistrySetting,
  listRegistrySettings,
  updateRegistrySetting,
} from './registrySettings';

beforeEach(() => vi.clearAllMocks());

describe('listRegistrySettings', () => {
  it('reads the registry route and returns its items', async () => {
    get.mockResolvedValue({ data: { items: [{ env_name: 'LDAP_SERVER', source: 'env' }] } });
    expect(await listRegistrySettings()).toEqual([{ env_name: 'LDAP_SERVER', source: 'env' }]);
    expect(get).toHaveBeenCalledWith('/admin/settings/registry');
  });
});

describe('updateRegistrySetting and removeRegistrySetting', () => {
  it('PUTs the value and DELETEs the stored value by name', async () => {
    put.mockResolvedValue({ data: { env_name: 'A_B', value: 3 } });
    del.mockResolvedValue({ data: { env_name: 'A_B', value: 1 } });
    expect(await updateRegistrySetting('A_B', 3)).toEqual({ env_name: 'A_B', value: 3 });
    expect(put).toHaveBeenCalledWith('/admin/settings/registry/A_B', { value: 3 });
    expect(await removeRegistrySetting('A_B')).toEqual({ env_name: 'A_B', value: 1 });
    expect(del).toHaveBeenCalledWith('/admin/settings/registry/A_B');
  });
});
