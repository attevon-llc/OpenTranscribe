/**
 * The last-run badge of directory sync tells the three outcomes apart: a clean pass, a pass that
 * left some accounts unchecked (nothing was changed for them), and a run that could not reach the
 * directory at all.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());

const api = vi.hoisted(() => ({
  getDirectorySyncSettings: vi.fn(),
  updateDirectorySyncSettings: vi.fn(),
  getDirectorySyncStatus: vi.fn(),
  runDirectorySyncNow: vi.fn(),
}));
vi.mock('$lib/api/directorySyncApi', () => api);
vi.mock('$stores/app/toast', () => ({ toastStore: { success: vi.fn(), error: vi.fn() } }));

import DirectorySyncSettings from './DirectorySyncSettings.svelte';
import en from '$lib/i18n/locales/en.json';

const settings = {
  enabled: true,
  schedule: '0 4 * * *',
  dry_run: false,
  max_disables_per_run: 10,
};

async function renderWith(last_result: Record<string, unknown>) {
  api.getDirectorySyncSettings.mockResolvedValue(settings);
  api.getDirectorySyncStatus.mockResolvedValue({
    ...settings,
    next_due: false,
    last_run_at: '2026-11-01T04:00:00Z',
    last_result,
  });
  render(DirectorySyncSettings);
  await waitFor(() => expect(api.getDirectorySyncStatus).toHaveBeenCalled());
}

const label = (key: keyof typeof en) => en[key];

describe('DirectorySyncSettings last run', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows a degraded run as partial, with its explanation, not as failed', async () => {
    await renderWith({
      status: 'degraded',
      error: '2 account(s) could not be checked and were left unchanged',
    });
    expect(await screen.findByText(label('settings.directorySync.lastRunDegraded'))).toBeTruthy();
    expect(screen.queryByText(label('settings.directorySync.lastRunFailed'))).toBeNull();
    expect(screen.getByText(/2 account\(s\) could not be checked/)).toBeTruthy();
  });

  it('still shows an unreachable directory as failed', async () => {
    await renderWith({ status: 'directory_unavailable', error: 'down' });
    expect(await screen.findByText(label('settings.directorySync.lastRunFailed'))).toBeTruthy();
    expect(screen.queryByText(label('settings.directorySync.lastRunDegraded'))).toBeNull();
  });
});
