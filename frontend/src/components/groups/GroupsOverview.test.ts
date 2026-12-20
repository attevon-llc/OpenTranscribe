/**
 * The groups list: owned groups and groups the user belongs to are separate sections, search
 * filters both, an empty list shows the empty state, a failed load shows its error with a retry,
 * and creating a group adds it to the list.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en', plurals: true })
);
vi.mock('$stores/toast');
vi.mock('./GroupDetailPanel.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

const api = vi.hoisted(() => ({
  fetchGroups: vi.fn(),
  fetchGroupDetail: vi.fn(),
  createGroup: vi.fn(),
}));
vi.mock('$lib/api/groups', () => ({ GroupsApi: api }));

import GroupsOverview from './GroupsOverview.svelte';
import { groupsStore } from '$stores/groups/groups';
import { toastStore } from '$stores/toast';
import type { Group, GroupRole } from '$lib/types/groups';
import { defined } from '$testMocks/defined';

const toast = vi.mocked(toastStore);

const group = (
  uuid: string,
  name: string,
  my_role: GroupRole,
  description: string | null = null
): Group => ({
  uuid,
  name,
  description,
  member_count: 3,
  my_role,
  owner: { uuid: 'o1', full_name: 'Olive Owner', email: 'olive@example.com' },
  created_at: '2026-01-01T00:00:00Z',
});

beforeEach(() => {
  vi.clearAllMocks();
  groupsStore.reset();
});

describe('GroupsOverview', () => {
  it('splits owned groups from groups the user is a member of', async () => {
    api.fetchGroups.mockResolvedValue([
      group('g1', 'Mine', 'owner'),
      group('g2', 'Theirs', 'member'),
    ]);
    render(GroupsOverview);

    expect(await screen.findByText('Mine')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'My Groups' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Member Of' })).toBeInTheDocument();
    expect(screen.getByText('Owner: Olive Owner')).toBeInTheDocument();
  });

  it('shows the empty state when the user has no groups', async () => {
    api.fetchGroups.mockResolvedValue([]);
    render(GroupsOverview);

    expect(await screen.findByText('No groups yet')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'My Groups' })).toBeNull();
  });

  it('filters by name or description and says when nothing matches', async () => {
    api.fetchGroups.mockResolvedValue([
      group('g1', 'Alpha', 'owner', 'research notes'),
      group('g2', 'Beta', 'member'),
    ]);
    render(GroupsOverview);
    await screen.findByText('Alpha');

    const search = screen.getByPlaceholderText('Search groups...');
    await fireEvent.input(search, { target: { value: 'RESEARCH' } });
    expect(screen.getByText('Alpha')).toBeInTheDocument();
    expect(screen.queryByText('Beta')).toBeNull();

    await fireEvent.input(search, { target: { value: 'zzz' } });
    expect(screen.getByText('No groups match your search')).toBeInTheDocument();
  });

  it('shows the load error with a retry that loads again', async () => {
    api.fetchGroups.mockRejectedValueOnce({
      response: { status: 500, data: { detail: 'db down' } },
    });
    api.fetchGroups.mockResolvedValueOnce([group('g1', 'Recovered', 'owner')]);
    render(GroupsOverview);

    expect(await screen.findByText('db down')).toBeInTheDocument();
    expect(toast.error).toHaveBeenCalledWith('db down');
    await fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(await screen.findByText('Recovered')).toBeInTheDocument();
    expect(api.fetchGroups).toHaveBeenCalledTimes(2);
  });

  it('creates a group and lists it without reloading', async () => {
    api.fetchGroups.mockResolvedValue([group('g1', 'Alpha', 'owner')]);
    api.createGroup.mockResolvedValue(group('g3', 'Fresh', 'owner'));
    render(GroupsOverview);
    await screen.findByText('Alpha');

    await fireEvent.click(screen.getByRole('button', { name: 'Create Group' }));
    await fireEvent.input(await screen.findByLabelText('Group Name'), {
      target: { value: '  Fresh ' },
    });
    const buttons = screen.getAllByRole('button', { name: 'Create Group' });
    await fireEvent.click(defined(buttons[buttons.length - 1]));

    await waitFor(() =>
      expect(api.createGroup).toHaveBeenCalledWith({ name: 'Fresh', description: undefined })
    );
    expect(await screen.findByText('Fresh')).toBeInTheDocument();
    expect(api.fetchGroups).toHaveBeenCalledTimes(1);
  });

  it('opens the detail for a card and reloads the list when a group event arrives', async () => {
    api.fetchGroups.mockResolvedValue([group('g1', 'Alpha', 'owner')]);
    api.fetchGroupDetail.mockResolvedValue({
      ...group('g1', 'Alpha', 'owner'),
      members: [],
      updated_at: '',
    });
    render(GroupsOverview);
    await screen.findByText('Alpha');

    window.dispatchEvent(new Event('group-member-added'));
    await waitFor(() => expect(api.fetchGroups).toHaveBeenCalledTimes(2));

    await fireEvent.click(screen.getByText('Alpha'));
    await waitFor(() => expect(api.fetchGroupDetail).toHaveBeenCalledWith('g1'));
    await waitFor(() => expect(screen.queryByText('My Groups')).toBeNull());
  });
});
