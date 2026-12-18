/**
 * The Settings modal's Users section data: the account list the table shows, answered by the
 * server (`GET /admin/users?q=`), and the file-recovery request the table's rows can start.
 *
 * A per-modal factory. The newest answer wins: a slower earlier request never overwrites a later one.
 */
import { get, writable, type Readable } from 'svelte/store';
import { t } from '$stores/locale';
import { toastStore } from '$stores/toast';
import { getErrorMessage } from '$lib/utils/apiError';
import {
  fetchAdminUsers,
  recoverUserFilesRequest,
  type AdminUserRow,
} from '$lib/settings/adminLoaders';

export interface AdminUsersState {
  users: AdminUserRow[];
  loading: boolean;
}

export interface AdminUsers extends Readable<AdminUsersState> {
  /** Loads the list; `showLoading` is false for a silent refresh (less flicker). */
  load(showLoading?: boolean): Promise<void>;
  /** Silent reload after a change. */
  refresh(): Promise<void>;
  /** The table's search box: remember the query and reload silently. */
  search(query: string): Promise<void>;
  recoverFiles(userId: string): Promise<void>;
}

export function createAdminUsers(): AdminUsers {
  const state = writable<AdminUsersState>({ users: [], loading: false });
  let query = '';
  let request = 0;
  const tr = (key: string) => get(t)(key);

  async function load(showLoading = true) {
    if (showLoading) state.update((s) => ({ ...s, loading: true }));
    const mine = ++request;
    try {
      const found = await fetchAdminUsers(query);
      if (mine === request) state.update((s) => ({ ...s, users: found }));
    } catch (err: unknown) {
      console.error('Error loading admin users:', err);
      toastStore.error(getErrorMessage(err, tr('settings.toast.usersLoadFailed')));
    } finally {
      if (showLoading) state.update((s) => ({ ...s, loading: false }));
    }
  }

  async function recoverFiles(userId: string) {
    try {
      await recoverUserFilesRequest(userId);
      toastStore.success(tr('settings.toast.userRecoveryInitiated'));
    } catch (err: unknown) {
      console.error('Error recovering user files:', err);
      toastStore.error(getErrorMessage(err, tr('settings.toast.userRecoveryFailed')));
    }
  }

  return {
    subscribe: state.subscribe,
    load,
    refresh: () => load(false),
    search: (next) => {
      query = next;
      return load(false);
    },
    recoverFiles,
  };
}
