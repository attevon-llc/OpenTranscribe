import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

const { listLockedAccounts } = vi.hoisted(() => ({ listLockedAccounts: vi.fn() }));

vi.mock('$stores/app/locale', () => ({
  t: {
    subscribe: (run: (value: (key: string, o?: Record<string, unknown>) => string) => void) => (
      run((k, o) => (o && 'count' in o ? `${k}:${String(o.count)}` : k)), () => {}
    ),
  },
  locale: { subscribe: (run: (value: string) => void) => (run('en'), () => {}) },
}));
vi.mock('$stores/app/toast', () => ({ toastStore: { error: vi.fn(), success: vi.fn() } }));
vi.mock('$lib/api/admin', () => ({ AdminApi: { listLockedAccounts } }));

import LockedAccountsPanel from './LockedAccountsPanel.svelte';
import type { LockedAccount, LockedAccountsList } from '$lib/api/admin';

function account(identifier: string): LockedAccount {
  return {
    identifier,
    is_locked: true,
    failed_attempts: 5,
    lockout_count: 1,
    locked_until: '2026-12-13T12:00:00Z',
    first_failed_attempt: null,
    last_failed_attempt: null,
    admin_unlocked_at: null,
    user_uuid: null,
    full_name: null,
    is_active: null,
    auth_type: null,
  };
}

function listing(over: Partial<LockedAccountsList> = {}): LockedAccountsList {
  return {
    accounts: [],
    next_cursor: null,
    lockout_enabled: true,
    store_backend: 'redis',
    truncated: false,
    malformed_records: 0,
    ...over,
  };
}

beforeEach(() => {
  listLockedAccounts.mockReset();
});

describe('LockedAccountsPanel', () => {
  it('lists the readable accounts and says how many records it could not read', async () => {
    listLockedAccounts.mockResolvedValue(
      listing({ accounts: [account('a@example.com')], malformed_records: 2 })
    );
    render(LockedAccountsPanel);

    expect(await screen.findByText('a@example.com')).toBeTruthy();
    expect(screen.getByText('settings.lockedAccounts.malformedRecords:2')).toBeTruthy();
    expect(screen.queryByText('settings.lockedAccounts.loadFailed')).toBeNull();
  });

  it('an empty page with only unreadable records is not "nobody is locked"', async () => {
    listLockedAccounts.mockResolvedValue(listing({ malformed_records: 1 }));
    render(LockedAccountsPanel);

    expect(await screen.findByText('settings.lockedAccounts.malformedRecords:1')).toBeTruthy();
    expect(screen.queryByText('settings.lockedAccounts.noneLocked')).toBeNull();
  });

  it('a clean listing shows no unreadable-records banner', async () => {
    listLockedAccounts.mockResolvedValue(listing({ accounts: [account('a@example.com')] }));
    render(LockedAccountsPanel);

    expect(await screen.findByText('a@example.com')).toBeTruthy();
    expect(screen.queryByText(/settings\.lockedAccounts\.malformedRecords/)).toBeNull();
  });

  it('a clean, complete, empty listing says nobody is locked', async () => {
    listLockedAccounts.mockResolvedValue(listing());
    render(LockedAccountsPanel);

    expect(await screen.findByText('settings.lockedAccounts.noneLocked')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'common.loadMore' })).toBeNull();
  });

  it('an empty page with a next cursor offers Load more, never "No accounts are locked"', async () => {
    listLockedAccounts
      .mockResolvedValueOnce(listing({ next_cursor: '7' }))
      .mockResolvedValueOnce(listing({ accounts: [account('later@example.com')] }));
    render(LockedAccountsPanel);

    const more = await screen.findByRole('button', { name: 'common.loadMore' });
    expect(screen.queryByText('settings.lockedAccounts.noneLocked')).toBeNull();

    await fireEvent.click(more);
    expect(await screen.findByText('later@example.com')).toBeTruthy();
    expect(listLockedAccounts).toHaveBeenLastCalledWith({ cursor: '7', limit: 50 });
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'common.loadMore' })).toBeNull()
    );
  });

  it('the unreadable count adds up across loaded pages', async () => {
    listLockedAccounts
      .mockResolvedValueOnce(
        listing({ accounts: [account('a@example.com')], next_cursor: '3', malformed_records: 1 })
      )
      .mockResolvedValueOnce(
        listing({ accounts: [account('b@example.com')], malformed_records: 2 })
      );
    render(LockedAccountsPanel);

    await fireEvent.click(await screen.findByRole('button', { name: 'common.loadMore' }));

    expect(await screen.findByText('b@example.com')).toBeTruthy();
    expect(screen.getByText('settings.lockedAccounts.malformedRecords:3')).toBeTruthy();
  });
});
