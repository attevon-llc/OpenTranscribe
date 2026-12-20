/**
 * An organization administrator accepts a legal document for the organization. The server
 * decides who may; the component sends the org-scoped acceptance, shows which documents are
 * already accepted and maps the forbidden code to its own message.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);

const acknowledge = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/legal', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/legal')>()),
  acknowledgeLegalDocument: acknowledge,
}));

import LegalOrgAcceptance from './LegalOrgAcceptance.svelte';
import { OPERATOR_ACK_KEY, type LegalDocumentSummary } from '$lib/api/legal';

const doc = (over: Partial<LegalDocumentSummary>): LegalDocumentSummary => ({
  key: 'terms',
  title: 'Terms of use',
  version: '1',
  status: 'active',
  audience: 'all',
  sha256: 'abc',
  requires_acknowledgment: true,
  acknowledged: false,
  acknowledged_at: null,
  organization_acknowledged: false,
  organization_acknowledged_at: null,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe('LegalOrgAcceptance', () => {
  it('lists documents, hides the operator acknowledgment and shows accepted ones as accepted', () => {
    render(LegalOrgAcceptance, {
      docs: [
        doc({ key: 'terms', title: 'Terms of use' }),
        doc({
          key: 'privacy',
          title: 'Privacy notice',
          organization_acknowledged: true,
          organization_acknowledged_at: '2026-01-02T03:04:05Z',
        }),
        doc({ key: OPERATOR_ACK_KEY, title: 'Operator acknowledgment' }),
      ],
    });

    expect(screen.getByText('Terms of use')).toBeInTheDocument();
    expect(screen.getByText('Privacy notice')).toBeInTheDocument();
    expect(screen.queryByText('Operator acknowledgment')).toBeNull();
    expect(screen.getAllByTestId('legal-org-accept-btn')).toHaveLength(1);
    expect(screen.getByTestId('legal-org-accepted').textContent).toMatch(
      /^Accepted for the organization on /
    );
  });

  it('sends the acceptance with the organization scope and tells the parent', async () => {
    acknowledge.mockResolvedValue(undefined);
    const accepted = vi.fn();
    render(LegalOrgAcceptance, { props: { docs: [doc({})] }, events: { accepted } } as never);

    await fireEvent.click(screen.getByTestId('legal-org-accept-btn'));

    await waitFor(() => expect(accepted).toHaveBeenCalledTimes(1));
    expect(acknowledge).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'terms' }),
      'organization'
    );
  });

  it('shows the forbidden message for the server refusal code', async () => {
    acknowledge.mockRejectedValue({
      response: { data: { detail: { code: 'legal_org_acceptance_forbidden' } } },
    });
    render(LegalOrgAcceptance, { docs: [doc({})] });

    await fireEvent.click(screen.getByTestId('legal-org-accept-btn'));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Only an administrator of this organization can accept on its behalf.'
    );
  });

  it('shows the generic failure message for any other error', async () => {
    acknowledge.mockRejectedValue(new Error('boom'));
    render(LegalOrgAcceptance, { docs: [doc({})] });

    await fireEvent.click(screen.getByTestId('legal-org-accept-btn'));

    expect(await screen.findByRole('alert')).toHaveTextContent('could not be saved');
  });
});
