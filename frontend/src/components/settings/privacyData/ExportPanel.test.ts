/**
 * My exports (issue #1132): the panel renders the server's export states (pending/running, ready,
 * failed), polls while one is still building, asks for the download link only for a ready export,
 * and says why when the server refuses a request.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
const api = vi.hoisted(() => ({
  listMyExports: vi.fn(),
  createMyExport: vi.fn(),
  downloadMyExport: vi.fn(),
}));
vi.mock('$lib/api/privacyRights', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacyRights')>()),
  PrivacyRightsApi: api,
}));

import ExportPanel from './ExportPanel.svelte';

const item = (over: Record<string, unknown> = {}) => ({
  uuid: 'e-1',
  scope: 'account',
  status: 'ready',
  counts: {},
  size_bytes: 2048,
  created_at: '2026-12-01T10:00:00Z',
  expires_at: '2026-12-08T10:00:00Z',
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
});
afterEach(() => vi.useRealTimers());

describe('ExportPanel', () => {
  it('shows a ready export with a download button and a failed one without', async () => {
    api.listMyExports.mockResolvedValue({
      items: [item(), item({ uuid: 'e-2', status: 'failed' })],
      next_cursor: null,
    });
    render(ExportPanel);
    expect(await screen.findByTestId('export-ready')).toBeInTheDocument();
    expect(screen.getByTestId('export-failed')).toBeInTheDocument();
    expect(screen.getAllByText('privacyData.export.download')).toHaveLength(1);
  });

  it('keeps reading the list while an export is being built, then stops', async () => {
    api.listMyExports
      .mockResolvedValueOnce({ items: [item({ status: 'running' })], next_cursor: null })
      .mockResolvedValue({ items: [item({ status: 'ready' })], next_cursor: null });
    render(ExportPanel, { pollMs: 10 });
    expect(await screen.findByTestId('export-running')).toBeInTheDocument();
    expect(await screen.findByTestId('export-ready')).toBeInTheDocument();
    const calls = api.listMyExports.mock.calls.length;
    await new Promise((r) => setTimeout(r, 60));
    expect(api.listMyExports.mock.calls.length).toBe(calls);
  });

  it('adds the export the server created to the top of the list', async () => {
    api.listMyExports.mockResolvedValue({ items: [], next_cursor: null });
    api.createMyExport.mockResolvedValue(item({ uuid: 'e-9', status: 'pending' }));
    render(ExportPanel, { pollMs: 100000 });
    await fireEvent.click(await screen.findByTestId('export-request'));
    expect(await screen.findByTestId('export-pending')).toBeInTheDocument();
    expect(api.createMyExport).toHaveBeenCalledWith('account');
  });

  it('says why the server refused a request', async () => {
    api.listMyExports.mockResolvedValue({ items: [], next_cursor: null });
    api.createMyExport.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'export_disabled' } } },
    });
    vi.spyOn(console, 'error').mockImplementation(() => {});
    render(ExportPanel);
    await fireEvent.click(await screen.findByTestId('export-request'));
    expect(await screen.findByTestId('export-error')).toHaveTextContent(
      'privacyData.error.exportDisabled'
    );
  });

  it('asks the server for a download link for a ready export', async () => {
    api.listMyExports.mockResolvedValue({ items: [item()], next_cursor: null });
    api.downloadMyExport.mockResolvedValue({ url: 'https://files.example/x', expires_at: 'z' });
    const assign = vi.fn();
    vi.stubGlobal('location', { ...window.location, assign });
    render(ExportPanel);
    await fireEvent.click(await screen.findByText('privacyData.export.download'));
    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://files.example/x'));
    expect(api.downloadMyExport).toHaveBeenCalledWith('e-1');
    vi.unstubAllGlobals();
  });
});
