/**
 * The signed-in admin and a user row for the `UserManagementTable.*` suites. `vi.mock` stays in
 * each test file: `const mocks = await vi.hoisted(() => import('$testMocks/userTableFixtures'));`
 * then `vi.mock('$stores/auth/auth', () => mocks.authModule())`. Imports no app module.
 */
import { writable } from 'svelte/store';

const currentUser = writable<{ uuid: string; role: string } | null>(null);

/** `$stores/auth/auth` as the table reads it: the signed-in user. */
export const authModule = () => ({ user: currentUser });

/** Signs in the administrator the table renders for. */
export function setCurrentUser(uuid: string, role: 'admin' | 'super_admin') {
  currentUser.set({ uuid, role });
}

/** A local, active user row. */
export function makeUser(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    uuid: 'u-1',
    email: 'alice@example.com',
    full_name: 'Alice Example',
    role: 'user',
    created_at: '2026-01-01T00:00:00Z',
    is_active: true,
    auth_type: 'local',
    ...overrides,
  };
}
