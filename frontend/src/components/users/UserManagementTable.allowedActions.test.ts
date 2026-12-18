/**
 * The table offers exactly the row actions the server allows (`allowed_actions` on each
 * `GET /admin/users` row, `services/accounts/admin_row_actions.py`). The gates themselves are
 * tested on the server; here only that the table renders what it is sent, whoever is viewing.
 * Unlock and file recovery are admin-tier with no target restriction, so every row but the
 * viewer's own has them.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/userTableFixtures'));
vi.mock('$lib/axios');

vi.mock('$stores/auth/auth', () => mocks.authModule());

vi.mock('$stores/toast');

vi.mock('$stores/locale');

import UserManagementTable from './UserManagementTable.svelte';
import { makeUser, setCurrentUser } from '$testMocks/userTableFixtures';
import { mockAxios } from '$testMocks/serviceMocks';

/** The action buttons rendered in one user's row, by their button class. */
function rowButtons(container: HTMLElement, name: string): string[] {
  const row = Array.from(container.querySelectorAll('tbody tr')).find(
    (tr) => tr.textContent?.includes(name)
  );
  if (!row) throw new Error(`no row for ${name}`);
  return Array.from(row.querySelectorAll('button.icon-button')).map(
    (b) => Array.from(b.classList).find((c) => c.endsWith('-button') && c !== 'icon-button') ?? ''
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockAxios.get.mockImplementation((url: string) => {
    if (url === '/auth/password-policy') return Promise.resolve({ data: { min_length: 12 } });
    return Promise.resolve({ data: [] });
  });
  // A super_admin viewer: nothing the table decides itself would hide a button.
  setCurrentUser('me-uuid', 'super_admin');
});

describe('row actions come from allowed_actions', () => {
  it('offers only unlock and file recovery when the server allows nothing', () => {
    const users = [makeUser({ full_name: 'Locked Down', allowed_actions: [] })];
    const { container } = render(UserManagementTable, { props: { users } });
    expect(rowButtons(container, 'Locked Down')).toEqual(['unlock-button', 'recover-button']);
  });

  it('offers each allowed action and nothing else', () => {
    const users = [
      makeUser({
        full_name: 'Some Rights',
        allowed_actions: ['reset_password', 'lock', 'force_logout', 'edit_expiration', 'delete'],
      }),
    ];
    const { container } = render(UserManagementTable, { props: { users } });
    expect(rowButtons(container, 'Some Rights')).toEqual([
      'reset-password-button',
      'lock-button',
      'unlock-button',
      'force-logout-button',
      'expiration-button',
      'recover-button',
      'delete-button',
    ]);
  });

  it('shows the local-fallback toggle only when it is allowed', () => {
    const users = [
      makeUser({
        uuid: 'u-1',
        full_name: 'With Toggle',
        allowed_actions: ['toggle_local_fallback'],
      }),
      makeUser({ uuid: 'u-2', full_name: 'No Toggle', allowed_actions: ['lock'] }),
    ];
    const { container } = render(UserManagementTable, { props: { users } });
    expect(rowButtons(container, 'With Toggle')).toContain('fallback-toggle-button');
    expect(rowButtons(container, 'No Toggle')).not.toContain('fallback-toggle-button');
  });
});
