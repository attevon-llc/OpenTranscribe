/**
 * IdP group mappings screen. The mapping set is per source: switching the source reloads, a
 * delete asks first and removes exactly the chosen mapping, and a failed list or delete is
 * reported. The create/edit form and the tester have their own suites and are stubbed.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$stores/toast');
vi.mock('./GroupMappingForm.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));
vi.mock('./GroupMappingTester.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

const mappings = vi.hoisted(() => ({ list: vi.fn(), remove: vi.fn() }));
vi.mock('$lib/api/groupMappings', () => ({ GroupMappingsApi: mappings }));
const groups = vi.hoisted(() => ({ fetchGroups: vi.fn() }));
vi.mock('$lib/api/groups', () => ({ GroupsApi: groups }));

import GroupMappingSettings from './GroupMappingSettings.svelte';
import { toastStore } from '$stores/toast';
import type { GroupMapping } from '$lib/api/groupMappings';
import { defined } from '$testMocks/defined';

const toast = vi.mocked(toastStore);

const mapping = (over: Partial<GroupMapping>): GroupMapping => ({
  uuid: 'm1',
  source: 'ldap',
  claim_value: 'CN=Legal,OU=Groups',
  group_uuid: 'g1',
  group_name: 'Legal',
  grants_role: null,
  description: null,
  member_count: 4,
  created_at: '',
  updated_at: '',
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  groups.fetchGroups.mockResolvedValue([]);
  mappings.list.mockResolvedValue([]);
});

describe('GroupMappingSettings', () => {
  it('starts on LDAP and shows each mapping with its group, role and member count', async () => {
    mappings.list.mockResolvedValue([
      mapping({}),
      mapping({
        uuid: 'm2',
        claim_value: 'admins',
        group_uuid: null,
        group_name: null,
        grants_role: 'admin',
        member_count: 1,
      }),
    ]);
    render(GroupMappingSettings);

    expect(await screen.findByText('CN=Legal,OU=Groups')).toBeInTheDocument();
    expect(mappings.list).toHaveBeenCalledWith('ldap');
    const rows = screen.getAllByRole('row').slice(1);
    expect(within(defined(rows[0])).getByText('Legal')).toBeInTheDocument();
    expect(within(defined(rows[0])).getByText('No role')).toBeInTheDocument();
    expect(within(defined(rows[1])).getByText('No group')).toBeInTheDocument();
    expect(within(defined(rows[1])).getByText('Administrator')).toBeInTheDocument();
  });

  it('shows the source-specific empty state', async () => {
    render(GroupMappingSettings);

    // The empty state is first drawn before the load starts; wait for the load to finish.
    await waitFor(() => expect(mappings.list).toHaveBeenCalledWith('ldap'));
    await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
    expect(screen.getByText('No mappings yet')).toBeInTheDocument();
    expect(screen.getByText(/Nothing is mapped from LDAP yet/)).toBeInTheDocument();
  });

  it('switching the source reloads the list for that source only', async () => {
    mappings.list.mockImplementation(async (source: string) =>
      source === 'oidc' ? [mapping({ uuid: 'o1', source: 'oidc', claim_value: 'legal-team' })] : []
    );
    render(GroupMappingSettings);
    await screen.findByText('No mappings yet');

    await fireEvent.click(screen.getByRole('button', { name: 'OIDC' }));

    expect(await screen.findByText('legal-team')).toBeInTheDocument();
    expect(mappings.list).toHaveBeenLastCalledWith('oidc');
    expect(screen.getByRole('button', { name: 'OIDC' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('does not reload when the current source is chosen again', async () => {
    render(GroupMappingSettings);
    await screen.findByText('No mappings yet');

    await fireEvent.click(screen.getByRole('button', { name: 'LDAP / AD' }));

    expect(mappings.list).toHaveBeenCalledTimes(1);
  });

  it('asks before deleting, then removes that mapping and reloads', async () => {
    mappings.list.mockResolvedValueOnce([
      mapping({}),
      mapping({ uuid: 'm2', claim_value: 'other' }),
    ]);
    mappings.list.mockResolvedValue([mapping({ uuid: 'm2', claim_value: 'other' })]);
    mappings.remove.mockResolvedValue(undefined);
    render(GroupMappingSettings);
    await screen.findByText('CN=Legal,OU=Groups');

    await fireEvent.click(defined(screen.getAllByRole('button', { name: 'Delete' })[0]));
    expect(mappings.remove).not.toHaveBeenCalled();
    expect(
      await screen.findByText(/Delete the mapping for "CN=Legal,OU=Groups"/)
    ).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(mappings.remove).toHaveBeenCalledWith('m1'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Mapping deleted'));
    await waitFor(() => expect(screen.queryByText('CN=Legal,OU=Groups')).toBeNull());
    expect(screen.getByText('other')).toBeInTheDocument();
  });

  it('cancelling the delete leaves the mapping alone', async () => {
    mappings.list.mockResolvedValue([mapping({})]);
    render(GroupMappingSettings);
    await screen.findByText('CN=Legal,OU=Groups');

    await fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-cancel'));

    expect(mappings.remove).not.toHaveBeenCalled();
    expect(screen.getByText('CN=Legal,OU=Groups')).toBeInTheDocument();
  });

  it('reports a failed delete and keeps the row', async () => {
    mappings.list.mockResolvedValue([mapping({})]);
    mappings.remove.mockRejectedValue(new Error('x'));
    render(GroupMappingSettings);
    await screen.findByText('CN=Legal,OU=Groups');

    await fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(toast.success).not.toHaveBeenCalled();
    expect(screen.getByText('CN=Legal,OU=Groups')).toBeInTheDocument();
  });

  it('reports a failed load and shows the empty state rather than stale rows', async () => {
    mappings.list.mockRejectedValue({ response: { data: { detail: 'forbidden' } } });
    render(GroupMappingSettings);

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('forbidden'));
    expect(await screen.findByText('No mappings yet')).toBeInTheDocument();
  });
});
