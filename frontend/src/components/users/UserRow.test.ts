/**
 * `UserRow` renders one account: the admission and verification badges, and either a role select
 * (when the server allows the role change) or the role as text. Actions arrive through a slot.
 */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import { makeUser } from '$testMocks/userTableFixtures';

vi.mock('$stores/locale');

import UserRowTestHost from './UserRowTestHost.svelte';

function mount(user: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  const onRoleChange = vi.fn();
  const view = render(UserRowTestHost, {
    props: { currentUser: makeUser(user), roleLabels: { user: 'User' }, onRoleChange, ...extra },
  });
  return { ...view, onRoleChange };
}

describe('UserRow', () => {
  it('badges an inactive, pending, service or unverified local account', () => {
    const { container } = mount({
      is_active: false,
      approval_status: 'pending',
      auth_type: 'local',
      email_verified: false,
    });
    const badges = [...container.querySelectorAll('.status-badge')].map(
      (b) => b.textContent?.trim()
    );
    expect(badges).toEqual([
      'userManagement.inactiveBadge',
      'userManagement.pendingBadge',
      'userManagement.unverifiedBadge',
    ]);
  });

  it('never badges an external account as unverified', () => {
    const { container } = mount({ auth_type: 'ldap', email_verified: false });
    expect(container.textContent).not.toContain('userManagement.unverifiedBadge');
  });

  it('shows a role select only when the server allows the change, and reports it', async () => {
    const { container, onRoleChange } = mount({});
    const select = container.querySelector('select') as HTMLSelectElement;
    await fireEvent.change(select, { target: { value: 'admin' } });
    expect(onRoleChange).toHaveBeenCalledWith('u-1', expect.any(Event));
  });

  it('shows the role as text when the change is not allowed', () => {
    const { container } = mount({ allowed_actions: [] });
    expect(container.querySelector('select')).toBeNull();
    expect(container.querySelector('.current-role')?.textContent?.trim()).toBe('User');
  });

  it('renders the actions slot in the last cell', () => {
    const { container } = mount({});
    expect(container.querySelector('td:last-child [data-testid="actions"]')?.textContent).toBe(
      'actions'
    );
  });
});
