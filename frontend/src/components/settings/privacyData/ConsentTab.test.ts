/**
 * The consent overview (issue #1132): each scope calls its own route, the state filter and the
 * cursor go to the server (never filtered in the browser), and an outdated notice is flagged.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
const api = vi.hoisted(() => ({
  listConsentAdmin: vi.fn(),
  listConsentOrg: vi.fn(),
  getProfileConsent: vi.fn(),
}));
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: api,
}));

import ConsentTab from './ConsentTab.svelte';

const row = (over: Record<string, unknown> = {}) => ({
  profile_uuid: 'p-1',
  name: 'Ada',
  owner_uuid: 'u-1',
  state: 'granted',
  restricted: false,
  purpose: 'cross_recording_identification',
  notice_key: 'us-biometric-release',
  notice_version: '1',
  recorded_at: '2026-12-01T10:00:00Z',
  notice_outdated: false,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('ConsentTab', () => {
  it('flags a consent given against text that has since changed', async () => {
    api.listConsentAdmin.mockResolvedValue({
      items: [
        row({ notice_outdated: true }),
        row({ profile_uuid: 'p-2', name: 'Bo', state: 'withdrawn' }),
      ],
      next_cursor: null,
    });
    render(ConsentTab, { scope: 'admin' });
    await screen.findByTestId('consent-table');
    expect(screen.getAllByTestId('consent-row')).toHaveLength(2);
    expect(screen.getAllByText('privacyData.consent.outdated')).toHaveLength(1);
  });

  it('uses the organization route for the organization scope', async () => {
    api.listConsentOrg.mockResolvedValue({ items: [row()], next_cursor: null });
    render(ConsentTab, { scope: 'org' });
    await screen.findByTestId('consent-table');
    expect(api.listConsentOrg).toHaveBeenCalled();
    expect(api.listConsentAdmin).not.toHaveBeenCalled();
  });

  it('sends the state filter and the cursor to the server', async () => {
    api.listConsentAdmin
      .mockResolvedValueOnce({ items: [row()], next_cursor: 'c1' })
      .mockResolvedValue({ items: [row({ profile_uuid: 'p-3' })], next_cursor: null });
    render(ConsentTab, { scope: 'admin' });
    await fireEvent.click(await screen.findByText('privacyData.loadMore'));
    await waitFor(() =>
      expect(api.listConsentAdmin).toHaveBeenLastCalledWith({
        state: undefined,
        cursor: 'c1',
        limit: 50,
      })
    );
    expect(await screen.findAllByTestId('consent-row')).toHaveLength(2);

    await fireEvent.change(screen.getByRole('combobox'), { target: { value: 'withdrawn' } });
    await waitFor(() =>
      expect(api.listConsentAdmin).toHaveBeenLastCalledWith({
        state: 'withdrawn',
        cursor: undefined,
        limit: 50,
      })
    );
  });

  it('opens the record history of a profile', async () => {
    api.listConsentAdmin.mockResolvedValue({ items: [row()], next_cursor: null });
    api.getProfileConsent.mockResolvedValue({
      records: [
        {
          uuid: 'r-1',
          action: 'grant',
          purpose: 'cross_recording_identification',
          lawful_basis: 'consent',
          notice_key: 'us-biometric-release',
          notice_version: '1',
          recorded_at: '2026-12-01T10:00:00Z',
        },
      ],
    });
    render(ConsentTab, { scope: 'admin' });
    await fireEvent.click(await screen.findByText('privacyData.consent.history'));
    expect(await screen.findByTestId('consent-history')).toHaveTextContent(
      'privacyData.consent.action.grant'
    );
    expect(api.getProfileConsent).toHaveBeenCalledWith('p-1');
  });
});
