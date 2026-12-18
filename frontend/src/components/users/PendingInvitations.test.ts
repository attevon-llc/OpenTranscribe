/** `PendingInvitations` renders the server-computed invitation list: loading, empty, rows, revoke. */
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/svelte';
import type { Invitation } from '$lib/api/invitations';

vi.mock('$stores/locale');

import PendingInvitations from './PendingInvitations.svelte';

const INVITATION = {
  uuid: 'i-1',
  email: 'new@example.com',
  full_name: 'New Person',
  role: 'admin',
  auth_type: 'ldap',
  status: 'pending',
  expires_at: '2026-02-01T00:00:00Z',
} as unknown as Invitation;

function mount(extra: Record<string, unknown> = {}) {
  const onRevoke = vi.fn();
  const view = render(PendingInvitations, {
    props: {
      invitations: [INVITATION],
      roleLabels: { admin: 'Administrator' },
      authTypeLabels: { ldap: 'LDAP' },
      statusLabels: { pending: 'Pending' },
      onRevoke,
      ...extra,
    },
  });
  return { ...view, onRevoke };
}

describe('PendingInvitations', () => {
  it('shows the loading text while the list loads', () => {
    const { container } = mount({ loading: true });
    expect(container.querySelector('.loading-state')?.textContent).toContain(
      'userManagement.loadingInvitations'
    );
    expect(container.querySelector('table')).toBeNull();
  });

  it('shows the empty state when there are no invitations', () => {
    const { container } = mount({ invitations: [] });
    expect(container.textContent).toContain('userManagement.noPendingInvitations');
    expect(container.querySelector('table')).toBeNull();
  });

  it('renders the label of the server-computed status, the role and the sign-in type', () => {
    const { container } = mount();
    const cells = [...container.querySelectorAll('tbody td')].map((c) => c.textContent?.trim());
    expect(cells).toContain('Administrator');
    expect(cells).toContain('LDAP');
    expect(cells.join('|')).toContain('Pending');
    expect(container.querySelector('.invite-name')?.textContent).toBe('New Person');
  });

  it('falls back to the raw value for a status it has no label for', () => {
    const { container } = mount({ statusLabels: {} });
    expect(container.querySelector('.status-badge')?.textContent?.trim()).toBe('pending');
  });

  it('revokes the row and disables its button while the revoke is in flight', async () => {
    const { container, onRevoke } = mount({ pendingUuid: 'i-1' });
    const button = container.querySelector('.delete-button') as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    const idle = mount();
    await fireEvent.click(idle.container.querySelector('.delete-button') as HTMLElement);
    expect(idle.onRevoke).toHaveBeenCalledWith(INVITATION);
    expect(onRevoke).not.toHaveBeenCalled();
  });
});
