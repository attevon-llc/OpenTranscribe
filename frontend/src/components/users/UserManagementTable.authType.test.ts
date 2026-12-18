/**
 * The admin user table offers "reset password" only to accounts that can hold a local
 * password: `local` rows, and `pki`/`oidc` rows whose `allow_local_fallback` is set. An
 * `ldap` row never gets it, fallback flag or not: its password lives in the directory and
 * the server refuses the write with a 400 (`assert_password_auth_possible`).
 * `rowPermissions.test.ts` pins the rule as a pure function; this pins the rendered table.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/userTableFixtures'));
vi.mock('$lib/axios');

vi.mock('$stores/auth/auth', () => mocks.authModule());

vi.mock('$stores/toast');

vi.mock('$stores/locale');

import UserManagementTable from './UserManagementTable.svelte';
import { setCurrentUser } from '$testMocks/userTableFixtures';
import { mockAxios } from '$testMocks/serviceMocks';
import { defined } from '$testMocks/defined';

function row(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    uuid: 'u-1',
    email: 'alice@example.com',
    full_name: 'Alice Example',
    role: 'user',
    created_at: '2026-01-01T00:00:00Z',
    is_active: true,
    ...overrides,
  };
}

function resetButtons(users: ReturnType<typeof row>[]) {
  const { container } = render(UserManagementTable, { props: { users } });
  return container.querySelectorAll('.reset-password-button');
}

beforeEach(() => {
  vi.clearAllMocks();
  mockAxios.get.mockResolvedValue({ data: [] });
  setCurrentUser('me-uuid', 'super_admin');
});

describe('reset-password action by auth_type', () => {
  it('is offered for a local account', () => {
    expect(resetButtons([row({ auth_type: 'local' })])).toHaveLength(1);
  });

  it('is never offered for an LDAP account', () => {
    expect(resetButtons([row({ auth_type: 'ldap' })])).toHaveLength(0);
  });

  it('is not offered for an LDAP account even with the local fallback flag set', () => {
    expect(resetButtons([row({ auth_type: 'ldap', allow_local_fallback: true })])).toHaveLength(0);
  });

  it('is offered for an OIDC account only once its local fallback is enabled', () => {
    expect(resetButtons([row({ auth_type: 'oidc', allow_local_fallback: false })])).toHaveLength(0);
    expect(resetButtons([row({ auth_type: 'oidc', allow_local_fallback: true })])).toHaveLength(1);
  });

  it('is decided per row in a mixed table', () => {
    const buttons = resetButtons([
      row({ uuid: 'u-local', auth_type: 'local', full_name: 'Local Person' }),
      row({ uuid: 'u-ldap', auth_type: 'ldap', full_name: 'Directory Person' }),
    ]);

    expect(buttons).toHaveLength(1);
    expect(defined(buttons[0]).getAttribute('title')).toBe('userManagement.resetPasswordFor');
    expect(defined(buttons[0]).closest('tr')?.textContent).toContain('Local Person');
  });
});
