/**
 * Pins what `UserManagementTable` renders today (rows, badges, both open forms and the
 * invitations list) so splitting it into parts cannot change the output. The snapshots hold the
 * normalised DOM (see `pinHtml`), not behaviour: behaviour is `UserManagementTable.test.ts`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/userTableFixtures'));
vi.mock('$lib/axios');
vi.mock('$stores/auth/auth', () => mocks.authModule());
vi.mock('$stores/toast');
vi.mock('$stores/locale');

import UserManagementTable from './UserManagementTable.svelte';
import { makeUser, setCurrentUser } from '$testMocks/userTableFixtures';
import { mockAxios } from '$testMocks/serviceMocks';
import { pinHtml } from '$testMocks/domPin';

const INVITATIONS = [
  {
    uuid: 'i-1',
    email: 'new@example.com',
    full_name: 'New Person',
    role: 'admin',
    auth_type: 'ldap',
    status: 'pending',
    expires_at: '2026-02-01T00:00:00Z',
  },
];

const USERS = [
  makeUser({ uuid: 'u-1', full_name: 'Alice Example' }),
  makeUser({
    uuid: 'u-2',
    full_name: 'Bob Held',
    email: 'bob@example.com',
    is_active: false,
    approval_status: 'pending',
    email_verified: false,
    account_expires_at: '2027-03-04T00:00:00Z',
    allow_local_fallback: true,
  }),
  makeUser({
    uuid: 'u-3',
    full_name: 'Svc Account',
    auth_type: 'service',
    approval_status: 'rejected',
    allowed_actions: [],
  }),
  makeUser({ uuid: 'me-uuid', full_name: 'Me Myself', role: 'super_admin' }),
];

beforeEach(() => {
  vi.clearAllMocks();
  mockAxios.get.mockImplementation((url: string) => {
    if (url === '/auth/password-policy') return Promise.resolve({ data: { min_length: 14 } });
    if (url === '/auth/invitations') return Promise.resolve({ data: INVITATIONS });
    return Promise.resolve({ data: [] });
  });
  setCurrentUser('me-uuid', 'super_admin');
});

async function mount(props: Record<string, unknown> = { users: USERS }) {
  const view = render(UserManagementTable, { props });
  await waitFor(() => expect(view.container.textContent).toContain('new@example.com'));
  return view;
}

describe('render pin', () => {
  it('rows, badges, action buttons and the invitations list', async () => {
    const { container } = await mount();
    expect(pinHtml(container)).toMatchSnapshot();
  });

  it('the loading and empty states', async () => {
    const loading = await mount({ users: [], loading: true });
    expect(pinHtml(loading.container)).toMatchSnapshot('loading');
    loading.unmount();
    const empty = await mount({ users: [] });
    expect(pinHtml(empty.container)).toMatchSnapshot('empty');
  });

  it('the invite form', async () => {
    const { container, getByText } = await mount();
    await fireEvent.click(getByText('userManagement.inviteUser'));
    expect(pinHtml(container)).toMatchSnapshot();
  });

  it('the add-user form, local and external', async () => {
    const { container, getByText } = await mount();
    await fireEvent.click(getByText('userManagement.addUser'));
    expect(pinHtml(container)).toMatchSnapshot('local');
    await fireEvent.change(container.querySelector('#auth-type') as HTMLSelectElement, {
      target: { value: 'ldap' },
    });
    expect(pinHtml(container)).toMatchSnapshot('external');
  });
});
