/**
 * The group detail panel: what an owner, an admin and a plain member may do. Delete is
 * owner-only and asks first; rename and description edits are owner/admin only; adding members
 * is owner/admin only. (The server enforces the same; the panel keeps a control from advertising
 * an action that would be refused.)
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en', plurals: true })
);
vi.mock('$stores/toast');
vi.mock('./GroupMemberSearch.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

const api = vi.hoisted(() => ({
  updateGroup: vi.fn(),
  deleteGroup: vi.fn(),
  fetchGroupDetail: vi.fn(),
}));
vi.mock('$lib/api/groups', () => ({ GroupsApi: api }));
vi.mock('$stores/auth/auth', async () => {
  const { writable } = await import('svelte/store');
  return { authStore: writable({ user: { uuid: 'me' } }) };
});

import GroupDetailPanel from './GroupDetailPanel.svelte';
import { toastStore } from '$stores/toast';
import type { GroupDetail, GroupRole } from '$lib/types/groups';

const toast = vi.mocked(toastStore);

const group = (my_role: GroupRole, over: Partial<GroupDetail> = {}): GroupDetail => ({
  uuid: 'g1',
  name: 'Research',
  description: 'Shared findings',
  member_count: 2,
  my_role,
  owner: { uuid: 'o1', full_name: 'Olive Owner', email: 'olive@example.com' },
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  members: [
    {
      uuid: 'm1',
      user_uuid: 'o1',
      email: 'olive@example.com',
      full_name: 'Olive Owner',
      role: 'owner',
      joined_at: '2026-01-01T00:00:00Z',
    },
    {
      uuid: 'm2',
      user_uuid: 'u2',
      email: 'sam@example.com',
      full_name: 'Sam Member',
      role: 'member',
      joined_at: '2026-01-02T00:00:00Z',
    },
  ],
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('GroupDetailPanel permissions', () => {
  it('shows the delete button to the owner only', () => {
    const owner = render(GroupDetailPanel, { group: group('owner') });
    expect(screen.getByRole('button', { name: /Delete Group/ })).toBeInTheDocument();
    owner.unmount();

    for (const role of ['admin', 'member'] as const) {
      const view = render(GroupDetailPanel, { group: group(role) });
      expect(screen.queryByRole('button', { name: /Delete Group/ })).toBeNull();
      view.unmount();
    }
  });

  it('lists the members and the owner name', () => {
    render(GroupDetailPanel, { group: group('member') });

    expect(screen.getByText('Sam Member')).toBeInTheDocument();
    expect(screen.getByText(/Owner: Olive Owner/)).toBeInTheDocument();
  });

  it('a plain member cannot start editing the name', async () => {
    render(GroupDetailPanel, { group: group('member') });

    await fireEvent.click(screen.getByText('Research'));

    expect(screen.queryByRole('textbox')).toBeNull();
  });
});

describe('GroupDetailPanel editing', () => {
  it('an admin renames the group and the panel reports the update', async () => {
    api.updateGroup.mockResolvedValue({ name: 'Research 2' });
    const updated = vi.fn();
    render(GroupDetailPanel, { props: { group: group('admin') }, events: { updated } } as never);

    await fireEvent.click(screen.getByText('Research'));
    const input = screen.getByRole('textbox') as HTMLInputElement;
    await fireEvent.input(input, { target: { value: '  Research 2 ' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(api.updateGroup).toHaveBeenCalledWith('g1', { name: 'Research 2' }));
    await waitFor(() => expect(updated).toHaveBeenCalledTimes(1));
    expect(toast.success).toHaveBeenCalledWith('Group updated successfully');
    expect(await screen.findByText('Research 2')).toBeInTheDocument();
  });

  it('saving an unchanged name makes no request', async () => {
    render(GroupDetailPanel, { group: group('owner') });

    await fireEvent.click(screen.getByText('Research'));
    await fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    expect(api.updateGroup).not.toHaveBeenCalled();
    expect(screen.queryByRole('textbox')).toBeNull();
  });

  it('Escape cancels a name edit and restores the stored name', async () => {
    render(GroupDetailPanel, { group: group('owner') });

    await fireEvent.click(screen.getByText('Research'));
    const input = screen.getByRole('textbox') as HTMLInputElement;
    await fireEvent.input(input, { target: { value: 'Changed' } });
    await fireEvent.keyDown(input, { key: 'Escape' });

    expect(api.updateGroup).not.toHaveBeenCalled();
    expect(screen.getByText('Research')).toBeInTheDocument();
  });

  it('shows the server message and keeps the editor open when the rename is refused', async () => {
    api.updateGroup.mockRejectedValue({
      response: { status: 409, data: { detail: 'Name taken' } },
    });
    render(GroupDetailPanel, { group: group('owner') });

    await fireEvent.click(screen.getByText('Research'));
    await fireEvent.input(screen.getByRole('textbox'), { target: { value: 'Taken' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Name taken'));
    expect(screen.getByRole('textbox')).toBeInTheDocument();
  });
});

describe('GroupDetailPanel delete', () => {
  it('asks first and deletes only after the owner confirms', async () => {
    api.deleteGroup.mockResolvedValue(undefined);
    const deleted = vi.fn();
    render(GroupDetailPanel, { props: { group: group('owner') }, events: { deleted } } as never);

    await fireEvent.click(screen.getByRole('button', { name: /Delete Group/ }));
    expect(api.deleteGroup).not.toHaveBeenCalled();
    expect(
      await screen.findByText(/Are you sure you want to delete this group/)
    ).toBeInTheDocument();

    await fireEvent.click(screen.getByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(api.deleteGroup).toHaveBeenCalledWith('g1'));
    await waitFor(() => expect(deleted).toHaveBeenCalledTimes(1));
    expect(toast.success).toHaveBeenCalledWith('Group deleted successfully');
  });

  it('cancelling the confirmation deletes nothing', async () => {
    render(GroupDetailPanel, { group: group('owner') });

    await fireEvent.click(screen.getByRole('button', { name: /Delete Group/ }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-cancel'));

    expect(api.deleteGroup).not.toHaveBeenCalled();
  });

  it('reports a refused delete and does not tell the parent it is gone', async () => {
    api.deleteGroup.mockRejectedValue({ response: { status: 403, data: { detail: 'Forbidden' } } });
    const deleted = vi.fn();
    render(GroupDetailPanel, { props: { group: group('owner') }, events: { deleted } } as never);

    await fireEvent.click(screen.getByRole('button', { name: /Delete Group/ }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Forbidden'));
    expect(deleted).not.toHaveBeenCalled();
  });
});
