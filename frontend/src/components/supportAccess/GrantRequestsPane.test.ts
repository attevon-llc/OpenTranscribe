import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

const { listRequests } = vi.hoisted(() => ({ listRequests: vi.fn() }));

vi.mock('$stores/app/locale', () => ({
  t: {
    subscribe: (run: (value: (key: string) => string) => void) => (run((k) => k), () => {}),
  },
  locale: { subscribe: (run: (value: string) => void) => (run('en'), () => {}) },
}));
vi.mock('$stores/app/toast', () => ({ toastStore: { error: vi.fn(), success: vi.fn() } }));
vi.mock('$lib/api/supportAccess', () => ({ SupportAccessApi: { listRequests } }));

import GrantRequestsPane from './GrantRequestsPane.svelte';
import type { GrantPage, SupportGrant } from '$lib/api/supportAccess';

function grant(n: number, status: SupportGrant['status']): SupportGrant {
  return {
    uuid: `g${n}`,
    status,
    target_kind: 'organization',
    grant_mode: 'approved',
    access_level: 'read',
    organization: { uuid: 'o1', name: 'Acme', slug: 'acme' },
    subject_user: null,
    grantee: { uuid: `u${n}`, full_name: `Grantee ${n}`, email: `g${n}@example.com` },
    reason: 'Customer reported a stuck transcript',
    ticket_ref: null,
    requested_duration_minutes: 60,
    requested_at: '2026-10-09T12:00:00Z',
    pending_expires_at: null,
    decided_by: null,
    decided_at: null,
    starts_at: null,
    expires_at: null,
    revoked_by: null,
    revoked_at: null,
  };
}

function page(items: SupportGrant[], next_cursor: string | null = null): GrantPage {
  return { items, limit: 25, next_cursor, server_time: '2026-10-09T12:00:00Z' };
}

/** Answer the pending query with `pending`, and each history query with the next queued page. */
function serve(pending: SupportGrant[], historyPages: GrantPage[]) {
  listRequests.mockImplementation((_perspective: string, params: { status?: string }) =>
    Promise.resolve(params.status === 'pending' ? page(pending) : historyPages.shift() ?? page([]))
  );
}

const historyCalls = () =>
  listRequests.mock.calls.filter(([, params]) => params.status !== 'pending');

beforeEach(() => {
  listRequests.mockReset();
});

describe('GrantRequestsPane history', () => {
  it('asks the server for history (every state but pending), never filtering in the client', async () => {
    serve([grant(1, 'pending')], [page([grant(2, 'denied')])]);
    render(GrantRequestsPane, { props: { perspective: 'org' } });

    expect(await screen.findByText('Grantee 2')).toBeTruthy();
    expect(historyCalls().at(0)?.[1]).toEqual({ status: 'history', limit: 25, cursor: null });
  });

  it('shows the empty state only when the history is empty AND there is no next page', async () => {
    serve([], [page([])]);
    render(GrantRequestsPane, { props: { perspective: 'org' } });

    expect(await screen.findByText('supportAccess.empty.history')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'supportAccess.loadMore' })).toBeNull();
  });

  it('never shows "No past requests." beside a Load more button', async () => {
    // A page with no rows but a cursor: rows exist further on, so the panel is not empty.
    serve([], [page([], 'cur-2'), page([grant(3, 'expired')])]);
    render(GrantRequestsPane, { props: { perspective: 'workspace' } });

    const more = await screen.findByRole('button', { name: 'supportAccess.loadMore' });
    expect(screen.queryByText('supportAccess.empty.history')).toBeNull();

    await fireEvent.click(more);
    expect(await screen.findByText('Grantee 3')).toBeTruthy();
    expect(historyCalls().at(1)?.[1]).toEqual({ status: 'history', limit: 25, cursor: 'cur-2' });
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'supportAccess.loadMore' })).toBeNull()
    );
  });

  it('Load more appends the next page and disappears once next_cursor is null', async () => {
    serve([], [page([grant(4, 'denied')], 'cur-2'), page([grant(5, 'revoked')])]);
    render(GrantRequestsPane, { props: { perspective: 'org' } });

    await fireEvent.click(await screen.findByRole('button', { name: 'supportAccess.loadMore' }));

    expect(await screen.findByText('Grantee 5')).toBeTruthy();
    expect(screen.getByText('Grantee 4')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'supportAccess.loadMore' })).toBeNull();
  });

  it('a chosen status filter is sent as itself, not as history', async () => {
    serve([], [page([grant(6, 'active')]), page([grant(7, 'denied')])]);
    render(GrantRequestsPane, { props: { perspective: 'org' } });
    await screen.findByText('Grantee 6');

    const select = screen.getByRole('combobox');
    await fireEvent.change(select, { target: { value: 'denied' } });

    expect(await screen.findByText('Grantee 7')).toBeTruthy();
    expect(historyCalls().at(-1)?.[1]).toEqual({ status: 'denied', limit: 25, cursor: null });
  });
});
