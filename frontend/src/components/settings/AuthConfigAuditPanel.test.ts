/**
 * The authentication-configuration change log. It reads a cursor-paged log per category,
 * switching category starts over, "Load more" appends the next page with the cursor the server
 * gave and disappears at the end, values arrive redacted and are rendered as received.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$stores/toast');

const api = vi.hoisted(() => ({ getAuditLog: vi.fn() }));
vi.mock('$lib/api/authConfig', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/authConfig')>()),
  AuthConfigApi: api,
}));

import AuthConfigAuditPanel from './AuthConfigAuditPanel.svelte';
import { toastStore } from '$stores/toast';
import type { AuthConfigAuditResponse } from '$lib/api/authConfig';
import { defined } from '$testMocks/defined';

const toast = vi.mocked(toastStore);

const entry = (
  n: number,
  over: Partial<AuthConfigAuditResponse> = {}
): AuthConfigAuditResponse => ({
  uuid: `e${n}`,
  config_key: `key_${n}`,
  old_value: 'old',
  new_value: 'new',
  change_type: 'update',
  ip_address: '10.0.0.1',
  created_at: '2026-01-02T03:04:05Z',
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

const bodyRows = () => screen.getAllByRole('row').slice(1);

describe('AuthConfigAuditPanel', () => {
  it('loads the first page of the local category with the page size', async () => {
    api.getAuditLog.mockResolvedValue({ items: [entry(1)], next_cursor: null });
    render(AuthConfigAuditPanel);

    expect(await screen.findByText('key_1')).toBeInTheDocument();
    expect(api.getAuditLog).toHaveBeenCalledWith('local', 100);
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });

  it('renders the change type, redacted values, a dash for empty ones and the IP', async () => {
    api.getAuditLog.mockResolvedValue({
      items: [
        entry(1, { change_type: 'create', old_value: null, new_value: '***' }),
        entry(2, { change_type: 'delete', old_value: 'x', new_value: '', ip_address: null }),
        entry(3, { change_type: 'rotate' }),
      ],
      next_cursor: null,
    });
    render(AuthConfigAuditPanel);
    await screen.findByText('key_1');

    const rows = bodyRows();
    const created = defined(rows[0]);
    const deleted = defined(rows[1]);
    const unknown = defined(rows[2]);
    expect(within(created).getByText('Created')).toBeInTheDocument();
    expect(within(created).getByText('***')).toBeInTheDocument();
    expect(within(created).getAllByText('—')).toHaveLength(1);
    expect(within(deleted).getByText('Deleted')).toBeInTheDocument();
    expect(within(deleted).getAllByText('—')).toHaveLength(2);
    expect(within(unknown).getByText('rotate')).toBeInTheDocument();
  });

  it('shows the actor column only when the server sends an actor', async () => {
    api.getAuditLog.mockResolvedValue({ items: [entry(1)], next_cursor: null });
    const first = render(AuthConfigAuditPanel);
    await screen.findByText('key_1');
    expect(screen.queryByRole('columnheader', { name: 'Changed by' })).toBeNull();
    first.unmount();

    api.getAuditLog.mockResolvedValue({
      items: [entry(1, { changed_by_email: 'admin@example.com' })],
      next_cursor: null,
    });
    render(AuthConfigAuditPanel);
    expect(await screen.findByText('admin@example.com')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Changed by' })).toBeInTheDocument();
  });

  it('Load more appends the next page using the cursor and goes away at the end', async () => {
    api.getAuditLog
      .mockResolvedValueOnce({ items: [entry(1)], next_cursor: 'c2' })
      .mockResolvedValueOnce({ items: [entry(2)], next_cursor: null });
    render(AuthConfigAuditPanel);
    await screen.findByText('key_1');

    await fireEvent.click(screen.getByRole('button', { name: 'Load more' }));

    expect(await screen.findByText('key_2')).toBeInTheDocument();
    expect(screen.getByText('key_1')).toBeInTheDocument();
    expect(api.getAuditLog).toHaveBeenLastCalledWith('local', 100, 'c2');
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });

  it('switching the category replaces the list and asks for that category', async () => {
    api.getAuditLog.mockImplementation(async (category: string) => ({
      items: [entry(category === 'mfa' ? 7 : 1)],
      next_cursor: null,
    }));
    render(AuthConfigAuditPanel);
    await screen.findByText('key_1');

    await fireEvent.change(screen.getByLabelText('Category'), { target: { value: 'mfa' } });

    expect(await screen.findByText('key_7')).toBeInTheDocument();
    expect(screen.queryByText('key_1')).toBeNull();
    expect(api.getAuditLog).toHaveBeenLastCalledWith('mfa', 100);
  });

  it('shows the empty state when the category has no changes', async () => {
    api.getAuditLog.mockResolvedValue({ items: [], next_cursor: null });
    render(AuthConfigAuditPanel);

    expect(await screen.findByText('No changes recorded')).toBeInTheDocument();
  });

  it('reports a failed load and shows the empty state, not stale rows', async () => {
    api.getAuditLog.mockRejectedValue({ response: { data: { detail: 'denied' } } });
    render(AuthConfigAuditPanel);

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('denied'));
    expect(await screen.findByText('No changes recorded')).toBeInTheDocument();
  });

  it('keeps the rows already loaded when a later page fails', async () => {
    api.getAuditLog
      .mockResolvedValueOnce({ items: [entry(1)], next_cursor: 'c2' })
      .mockRejectedValueOnce(new Error('boom'));
    render(AuthConfigAuditPanel);
    await screen.findByText('key_1');

    await fireEvent.click(screen.getByRole('button', { name: 'Load more' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(screen.getByText('key_1')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Load more' })).toBeEnabled();
  });
});
