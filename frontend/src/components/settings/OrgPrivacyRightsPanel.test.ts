/**
 * The organization administrator's data-rights panel reads only the organization routes: the
 * consent overview through the org list and the requests through the `org` scope. A call to the
 * instance-wide admin routes here would show one organization another's data.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);

const privacy = vi.hoisted(() => ({
  listConsentAdmin: vi.fn(),
  listConsentOrg: vi.fn(),
}));
vi.mock('$lib/api/privacy', () => ({ PrivacyApi: privacy }));

const rights = vi.hoisted(() => ({ listRequests: vi.fn() }));
vi.mock('$lib/api/privacyRights', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacyRights')>()),
  PrivacyRightsApi: rights,
}));

import OrgPrivacyRightsPanel from './OrgPrivacyRightsPanel.svelte';

beforeEach(() => {
  vi.clearAllMocks();
  privacy.listConsentOrg.mockResolvedValue({ items: [], next_cursor: null });
  rights.listRequests.mockResolvedValue({ items: [], next_cursor: null });
});

describe('OrgPrivacyRightsPanel', () => {
  it('lists consent through the organization route and never the instance-wide one', async () => {
    render(OrgPrivacyRightsPanel);

    expect(await screen.findByText('Consent overview')).toBeInTheDocument();
    expect(privacy.listConsentOrg).toHaveBeenCalledTimes(1);
    expect(privacy.listConsentAdmin).not.toHaveBeenCalled();
  });

  it('asks for the requests with the org scope', async () => {
    render(OrgPrivacyRightsPanel);

    expect(await screen.findByTestId('org-privacy-rights-panel')).toBeInTheDocument();
    await vi.waitFor(() => expect(rights.listRequests).toHaveBeenCalled());
    expect(rights.listRequests.mock.calls.every(([scope]) => scope === 'org')).toBe(true);
  });

  it('shows the empty states when the organization has no profiles or requests', async () => {
    render(OrgPrivacyRightsPanel);

    expect(await screen.findByText('No profiles match.')).toBeInTheDocument();
    expect(await screen.findByText('No requests match.')).toBeInTheDocument();
  });
});
