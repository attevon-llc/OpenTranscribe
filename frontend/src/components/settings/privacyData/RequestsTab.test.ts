/**
 * The request log (issue #1132): filters are query parameters, overdue is the server's flag, a
 * recorded request appears at the top, and the detail offers the moves the server allows.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
const api = vi.hoisted(() => ({
  listRequests: vi.fn(),
  recordRequest: vi.fn(),
  patchRequest: vi.fn(),
  createAdminExport: vi.fn(),
  createOrgExport: vi.fn(),
}));
vi.mock('$lib/api/privacyRights', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacyRights')>()),
  PrivacyRightsApi: api,
}));

import RequestsTab from './RequestsTab.svelte';

const request = (over: Record<string, unknown> = {}) => ({
  uuid: 'r-1',
  kind: 'access',
  status: 'received',
  channel: 'self_service',
  subject_user_uuid: 'u-1',
  received_at: '2026-12-01T10:00:00Z',
  due_at: '2026-12-31T10:00:00Z',
  effective_due_at: '2026-12-31T10:00:00Z',
  overdue: false,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('RequestsTab', () => {
  it('shows the overdue flag the server computed', async () => {
    api.listRequests.mockResolvedValue({
      items: [request({ overdue: true }), request({ uuid: 'r-2' })],
      next_cursor: null,
    });
    render(RequestsTab, { scope: 'admin' });
    await screen.findByTestId('request-list');
    expect(screen.getAllByText('privacyData.requests.overdue')).toHaveLength(1);
    expect(api.listRequests).toHaveBeenCalledWith('admin', expect.objectContaining({ limit: 50 }));
  });

  it('sends the overdue filter to the server', async () => {
    api.listRequests.mockResolvedValue({ items: [request()], next_cursor: null });
    render(RequestsTab, { scope: 'org' });
    await screen.findByTestId('request-list');
    await fireEvent.click(screen.getByLabelText('privacyData.requests.overdueOnly'));
    await waitFor(() =>
      expect(api.listRequests).toHaveBeenLastCalledWith(
        'org',
        expect.objectContaining({ overdue: true })
      )
    );
  });

  it('records a request that arrived outside the app and lists it first', async () => {
    api.listRequests.mockResolvedValue({ items: [request()], next_cursor: null });
    api.recordRequest.mockResolvedValue(
      request({ uuid: 'r-new', kind: 'erasure', channel: 'admin_recorded' })
    );
    render(RequestsTab, { scope: 'admin' });
    await fireEvent.click(await screen.findByText('privacyData.requests.recordButton'));
    const reference = await screen.findByLabelText('privacyData.requests.subjectReference');
    await fireEvent.input(reference, { target: { value: 'letter 4' } });
    await fireEvent.click(screen.getByText('privacyData.requests.record'));
    await waitFor(() =>
      expect(api.recordRequest).toHaveBeenCalledWith(
        'admin',
        expect.objectContaining({ kind: 'access', subject_reference: 'letter 4' })
      )
    );
    await waitFor(() => expect(screen.getAllByTestId('request-row')).toHaveLength(2));
    expect(screen.getAllByTestId('request-row')[0]).toHaveTextContent(
      'privacyData.requests.kinds.erasure'
    );
  });

  it('closes a request with an outcome and shows what the server returned', async () => {
    api.listRequests.mockResolvedValue({ items: [request()], next_cursor: null });
    api.patchRequest.mockResolvedValue(
      request({ status: 'completed', outcome: 'fulfilled', response_note: 'done' })
    );
    render(RequestsTab, { scope: 'admin' });
    await fireEvent.click(await screen.findByTestId('request-row'));
    await fireEvent.click(await screen.findByText('privacyData.requests.close'));
    await waitFor(() =>
      expect(api.patchRequest).toHaveBeenCalledWith('admin', 'r-1', {
        status: 'completed',
        outcome: 'fulfilled',
        response_note: undefined,
      })
    );
    await waitFor(() =>
      expect(screen.getByTestId('request-row')).toHaveTextContent(
        'privacyData.requests.status.completed'
      )
    );
    // A closed request has no moves left.
    await waitFor(() => expect(screen.queryByText('privacyData.requests.close')).toBeNull());
  });

  it('shows the server refusal when the request is no longer open', async () => {
    api.listRequests.mockResolvedValue({ items: [request()], next_cursor: null });
    api.patchRequest.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'not_open' } } },
    });
    render(RequestsTab, { scope: 'admin' });
    await fireEvent.click(await screen.findByTestId('request-row'));
    await fireEvent.click(await screen.findByText('privacyData.requests.start'));
    expect(await screen.findByText('privacyData.error.notOpen')).toBeInTheDocument();
  });
});
