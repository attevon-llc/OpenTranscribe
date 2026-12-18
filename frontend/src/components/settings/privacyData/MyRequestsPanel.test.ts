/**
 * My requests (issue #1132): sending a request, the re-authentication an erasure request needs,
 * and cancelling one that is still open (a closed one has no cancel button).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
const api = vi.hoisted(() => ({
  listMyRequests: vi.fn(),
  createMyRequest: vi.fn(),
  cancelMyRequest: vi.fn(),
}));
vi.mock('$lib/api/privacyRights', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacyRights')>()),
  PrivacyRightsApi: api,
}));

import MyRequestsPanel from './MyRequestsPanel.svelte';
import { toastStore as toast } from '$stores/app/toast';

const request = (over: Record<string, unknown> = {}) => ({
  uuid: 'r-1',
  kind: 'access',
  status: 'received',
  channel: 'self_service',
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

describe('MyRequestsPanel', () => {
  it('offers cancel only for requests that are still open', async () => {
    api.listMyRequests.mockResolvedValue({
      items: [request(), request({ uuid: 'r-2', status: 'completed', outcome: 'fulfilled' })],
      next_cursor: null,
    });
    render(MyRequestsPanel);
    await screen.findByTestId('my-request-list');
    expect(screen.getAllByText('privacyData.mine.cancelRequest')).toHaveLength(1);
  });

  it('sends the chosen kind and message and lists the new request first', async () => {
    api.listMyRequests.mockResolvedValue({ items: [], next_cursor: null });
    api.createMyRequest.mockResolvedValue(request({ kind: 'rectification' }));
    render(MyRequestsPanel);
    await screen.findByTestId('my-request-send');
    await fireEvent.change(screen.getByTestId('my-request-kind'), {
      target: { value: 'rectification' },
    });
    await fireEvent.click(screen.getByTestId('my-request-send'));
    await waitFor(() =>
      expect(api.createMyRequest).toHaveBeenCalledWith({
        kind: 'rectification',
        message: undefined,
        password: undefined,
        mfa_code: undefined,
      })
    );
    expect(await screen.findByTestId('my-request-list')).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalled();
  });

  it('asks for the password on an erasure request and shows the server refusal', async () => {
    api.listMyRequests.mockResolvedValue({ items: [], next_cursor: null });
    api.createMyRequest.mockRejectedValue({
      response: { status: 403, data: { detail: { code: 'reauth_required' } } },
    });
    render(MyRequestsPanel);
    await screen.findByTestId('my-request-send');
    expect(screen.queryByText('privacyData.mine.password')).toBeNull();
    await fireEvent.change(screen.getByTestId('my-request-kind'), { target: { value: 'erasure' } });
    expect(screen.getByText('privacyData.mine.password')).toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('my-request-send'));
    expect(await screen.findByTestId('my-request-error')).toHaveTextContent(
      'privacyData.error.reauthRequired'
    );
  });

  it('replaces a request with the server state after cancelling it', async () => {
    api.listMyRequests.mockResolvedValue({ items: [request()], next_cursor: null });
    api.cancelMyRequest.mockResolvedValue(request({ status: 'cancelled' }));
    render(MyRequestsPanel);
    await fireEvent.click(await screen.findByText('privacyData.mine.cancelRequest'));
    await waitFor(() => expect(screen.queryByText('privacyData.mine.cancelRequest')).toBeNull());
    expect(screen.getByText('privacyData.requests.status.cancelled')).toBeInTheDocument();
  });
});
