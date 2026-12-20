import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';

vi.mock('$lib/axios', () => {
  const axiosInstance = { get: vi.fn(), post: vi.fn(), patch: vi.fn() };
  return { default: axiosInstance, isRequestCancelled: () => false };
});
vi.mock('$stores/toast');
vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ plurals: true })
);

import axiosInstance from '$lib/axios';
import { toastStore } from '$stores/toast';
import { TakedownNoticesApi } from '$lib/api/takedownNotices';
import TakedownNoticesPanel from './TakedownNoticesPanel.svelte';
import { defined } from '$testMocks/defined';

const get = vi.mocked(axiosInstance.get);
const post = vi.mocked(axiosInstance.post);
const patch = vi.mocked(axiosInstance.patch);

const link = (over: Record<string, unknown> = {}) => ({
  uuid: 'l-1',
  file_uuid: 'f-1',
  file_title: 'Board meeting',
  file_exists: true,
  owner_user_uuid: 'u-1',
  organization_uuid: null,
  owner_reason: 'Removed after a copyright notice',
  status: 'open',
  quarantined_at: '2026-10-02T10:00:00Z',
  counter_notice_received_at: null,
  outcome_at: null,
  outcome_note: null,
  legal_hold_placed: true,
  ...over,
});

const notice = (over: Record<string, unknown> = {}) => ({
  uuid: 'n-1',
  notice_type: 'dmca',
  received_at: '2026-10-01T00:00:00Z',
  requester_reference: 'CASE-42',
  basis: 'internal legal basis text',
  recorded_by_authority: 'platform',
  handled_by_user_uuid: null,
  created_at: '2026-10-01T00:00:00Z',
  status: 'open',
  links: [link()],
  ...over,
});

// The list and the per-notice read share one mock, answered by path.
function serve(listed: unknown[], detail?: (uuid: string) => unknown) {
  get.mockImplementation(async (path: string) => {
    const match = /^\/admin\/takedown-notices\/([^/]+)$/.exec(path);
    if (match) return { data: detail ? detail(defined(match[1])) : listed[0] } as never;
    return { data: { notices: listed, limit: 50, next_cursor: null } } as never;
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  serve([notice()]);
});

describe('TakedownNoticesPanel', () => {
  it('re-reads a notice when it is opened, so a stale list cannot show a released file as open', async () => {
    serve([notice()], () =>
      notice({ links: [link({ status: 'released', outcome_at: '2026-10-05T00:00:00Z' })] })
    );
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());

    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));

    await waitFor(() => expect(screen.getByText('Released')).toBeInTheDocument());
    expect(get).toHaveBeenCalledWith('/admin/takedown-notices/n-1');
    expect(screen.queryByRole('button', { name: 'Mark upheld' })).toBeNull();
  });

  it('lists notices with their derived status, and expands one to show its basis and files', async () => {
    render(TakedownNoticesPanel);

    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());
    expect(defined(get.mock.calls[0])[0]).toBe('/admin/takedown-notices');
    expect(screen.queryByText('internal legal basis text')).toBeNull();

    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));

    expect(screen.getByText(/internal legal basis text/)).toBeInTheDocument();
    expect(screen.getByText('Board meeting')).toBeInTheDocument();
    expect(screen.getByText('Removed after a copyright notice')).toBeInTheDocument();
  });

  it('records a counter-notice for a file under takedown and shows the updated status', async () => {
    patch.mockResolvedValue({
      data: notice({ links: [link({ status: 'counter_notice' })] }),
    } as never);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());
    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));

    await fireEvent.click(screen.getByRole('button', { name: 'Record counter-notice' }));

    await waitFor(() =>
      expect(patch).toHaveBeenCalledWith('/admin/takedown-notices/n-1/files/f-1', {
        status: 'counter_notice',
      })
    );
    await waitFor(() => expect(screen.getByText('Counter-notice received')).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'Record counter-notice' })).toBeNull();
  });
});

describe('TakedownNoticesPanel: outcomes, notify and the form', () => {
  it('offers no outcome action for a released file or a purged one', async () => {
    serve([
      notice({
        links: [
          link({ status: 'released', outcome_at: '2026-10-05T00:00:00Z' }),
          link({ uuid: 'l-2', file_uuid: 'f-2', file_exists: false, file_title: null }),
        ],
      }),
    ]);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());
    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));

    expect(screen.queryByRole('button', { name: 'Record counter-notice' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Mark upheld' })).toBeNull();
    expect(screen.getByText('File deleted')).toBeInTheDocument();
  });

  it('shows a removed file as removed and offers neither an outcome nor a notice', async () => {
    serve([
      notice({
        status: 'resolved',
        links: [
          link({
            status: 'removed',
            file_exists: false,
            file_title: null,
            outcome_at: '2026-10-06T00:00:00Z',
          }),
        ],
      }),
    ]);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());
    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));

    expect(screen.getByText('Removed')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Mark upheld' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Record counter-notice' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Email the owners' })).toBeNull();
  });

  it('notify names no recipient: only the event goes to the server', async () => {
    post.mockResolvedValue({
      data: { sent: 1, failed: 0, skipped_no_transport: 0, already_notified: 0 },
    } as never);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());
    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));

    await fireEvent.click(screen.getByRole('button', { name: 'Email the owners' }));

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/admin/takedown-notices/n-1/notify', {
        event: 'quarantined',
      })
    );
    expect(toastStore.success).toHaveBeenCalledWith('1 owner emailed');
  });

  it('says so when no mail transport exists instead of reporting a send', async () => {
    post.mockResolvedValue({
      data: { sent: 0, failed: 0, skipped_no_transport: 1, already_notified: 0 },
    } as never);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());
    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));
    await fireEvent.click(screen.getByRole('button', { name: 'Email the owners' }));

    await waitFor(() => expect(toastStore.warning).toHaveBeenCalled());
    expect(toastStore.success).not.toHaveBeenCalled();
  });

  it('a fully released notice offers the restore email, never a takedown email', async () => {
    serve([
      notice({
        status: 'resolved',
        links: [link({ status: 'released', outcome_at: '2026-10-05T00:00:00Z' })],
      }),
    ]);
    post.mockResolvedValue({
      data: { sent: 1, failed: 0, skipped_no_transport: 0, already_notified: 0 },
    } as never);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());
    await fireEvent.click(screen.getByRole('button', { name: /\d/ }));

    expect(screen.queryByRole('button', { name: 'Email the owners' })).toBeNull();
    await fireEvent.click(
      screen.getByRole('button', { name: 'Email the owners that access was restored' })
    );

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/admin/takedown-notices/n-1/notify', {
        event: 'released',
      })
    );
  });
});

describe('TakedownNoticesPanel: recording a notice', () => {
  it('records a new notice from the form, which is invalid until reference and basis exist', async () => {
    post.mockResolvedValue({ data: notice({ links: [] }) } as never);
    const { container } = render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());

    await fireEvent.click(screen.getByRole('button', { name: 'Record a notice' }));
    const save = screen.getByRole('button', { name: 'Save notice' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await fireEvent.input(container.querySelector('#panel-notice-reference')!, {
      target: { value: 'CASE-9' },
    });
    await fireEvent.input(container.querySelector('#panel-notice-basis')!, {
      target: { value: 'basis' },
    });
    expect(save.disabled).toBe(false);
    await fireEvent.click(save);

    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(defined(post.mock.calls[0])[0]).toBe('/admin/takedown-notices');
    expect(defined(post.mock.calls[0])[1]).toMatchObject({
      notice_type: 'dmca',
      requester_reference: 'CASE-9',
      basis: 'basis',
    });
  });

  it('shows a clear empty state', async () => {
    serve([]);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('No notices recorded')).toBeInTheDocument());
  });
});

describe('Add notice form', () => {
  it('has a Cancel that closes the form and discards what was typed', async () => {
    const { container } = render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());

    await fireEvent.click(screen.getByRole('button', { name: 'Record a notice' }));
    await fireEvent.input(container.querySelector('#panel-notice-reference')!, {
      target: { value: 'CASE-9' },
    });
    const form = container.querySelector('form.record-form') as HTMLElement;
    await fireEvent.click(within(form).getByRole('button', { name: 'Cancel' }));

    expect(container.querySelector('form.record-form')).toBeNull();
    expect(post).not.toHaveBeenCalled();
    // Re-opening starts blank, and the toolbar button reads as the opener again.
    await fireEvent.click(screen.getByRole('button', { name: 'Record a notice' }));
    expect((container.querySelector('#panel-notice-reference') as HTMLInputElement).value).toBe('');
  });

  it('turns the toolbar button into Cancel while open, like Add user', async () => {
    const { container } = render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());

    await fireEvent.click(screen.getByRole('button', { name: 'Record a notice' }));
    const toolbar = container.querySelector('.toolbar') as HTMLElement;
    await fireEvent.click(within(toolbar).getByRole('button', { name: 'Cancel' }));

    expect(container.querySelector('form.record-form')).toBeNull();
  });
});

describe('Export', () => {
  function stubDownload() {
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: vi.fn(() => 'blob:x'),
      revokeObjectURL: vi.fn(),
    });
    return vi.spyOn(TakedownNoticesApi, 'export').mockResolvedValue({
      blob: new Blob(['x']),
      filename: 'notices',
      truncated: false,
    } as never);
  }

  it('is one Export button, not separate CSV and JSON buttons', async () => {
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());

    expect(screen.getByRole('button', { name: /Export/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Export CSV' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Export JSON' })).toBeNull();
  });

  it('is disabled with an explanation when there are no notices', async () => {
    serve([]);
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('No notices recorded')).toBeInTheDocument());

    const button = screen.getByRole('button', { name: /Export/ }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toBe('There are no notices to export yet.');
  });

  it('exports the format chosen from the menu', async () => {
    const exporter = stubDownload();
    render(TakedownNoticesPanel);
    await waitFor(() => expect(screen.getByText('CASE-42')).toBeInTheDocument());

    await fireEvent.click(screen.getByRole('button', { name: /Export/ }));
    await fireEvent.click(await screen.findByRole('menuitem', { name: 'JSON' }));
    await waitFor(() => expect(exporter).toHaveBeenCalledWith('json'));

    await fireEvent.click(screen.getByRole('button', { name: /Export/ }));
    await fireEvent.click(await screen.findByRole('menuitem', { name: 'CSV' }));
    await waitFor(() => expect(exporter).toHaveBeenLastCalledWith('csv'));
    expect(exporter).toHaveBeenCalledTimes(2);
    vi.unstubAllGlobals();
  });
});
