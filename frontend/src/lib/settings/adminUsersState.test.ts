/** The Users section data: the newest server answer wins, a silent refresh skips the spinner, and failures are toasted. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { get } from 'svelte/store';

const loaders = vi.hoisted(() => ({
  fetchAdminUsers: vi.fn(),
  recoverUserFilesRequest: vi.fn(),
}));
vi.mock('$lib/settings/adminLoaders', () => loaders);
vi.mock('$stores/locale');
vi.mock('$stores/toast');

import { createAdminUsers } from './adminUsersState';
import { toastStore } from '$stores/toast';

beforeEach(() => vi.clearAllMocks());

describe('createAdminUsers', () => {
  it('loads the list and shows the spinner only while loading', async () => {
    loaders.fetchAdminUsers.mockResolvedValue([{ uuid: 'a' }]);
    const users = createAdminUsers();
    const pending = users.load();
    expect(get(users).loading).toBe(true);
    await pending;
    expect(get(users)).toEqual({ users: [{ uuid: 'a' }], loading: false });
  });

  it('refreshes silently, without the spinner', async () => {
    loaders.fetchAdminUsers.mockResolvedValue([]);
    const users = createAdminUsers();
    const pending = users.refresh();
    expect(get(users).loading).toBe(false);
    await pending;
  });

  it('sends the search query to the server and keeps it for later reloads', async () => {
    loaders.fetchAdminUsers.mockResolvedValue([]);
    const users = createAdminUsers();
    await users.search('ali');
    await users.refresh();
    expect(loaders.fetchAdminUsers.mock.calls.map((c) => c[0])).toEqual(['ali', 'ali']);
  });

  it('lets only the newest answer through', async () => {
    let releaseFirst: (rows: unknown[]) => void = () => {};
    loaders.fetchAdminUsers
      .mockReturnValueOnce(new Promise((resolve) => (releaseFirst = resolve)))
      .mockResolvedValueOnce([{ uuid: 'new' }]);
    const users = createAdminUsers();
    const first = users.load(false);
    await users.load(false);
    releaseFirst([{ uuid: 'old' }]);
    await first;
    expect(get(users).users).toEqual([{ uuid: 'new' }]);
  });

  it('toasts a failed load and clears the spinner', async () => {
    loaders.fetchAdminUsers.mockRejectedValue(new Error('down'));
    const users = createAdminUsers();
    await users.load();
    expect(toastStore.error).toHaveBeenCalledTimes(1);
    expect(get(users).loading).toBe(false);
  });

  it('reports a file recovery and a failed one', async () => {
    const users = createAdminUsers();
    loaders.recoverUserFilesRequest.mockResolvedValueOnce(undefined);
    await users.recoverFiles('u1');
    expect(toastStore.success).toHaveBeenCalledWith('settings.toast.userRecoveryInitiated');
    loaders.recoverUserFilesRequest.mockRejectedValueOnce(new Error('no'));
    await users.recoverFiles('u1');
    expect(toastStore.error).toHaveBeenCalledTimes(1);
  });
});
