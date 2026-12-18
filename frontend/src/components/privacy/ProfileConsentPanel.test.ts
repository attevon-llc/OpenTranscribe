/**
 * A speaker profile's consent panel (issue #1132): shows the server's state, records a consent
 * against the notice in force (refetching it on a 409), withdraws only after the typed word, says
 * so when the purge could not be queued (503), and restricts or exports the profile.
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
  getProfileConsent: vi.fn(),
  listNotices: vi.fn(),
  grantProfileConsent: vi.fn(),
  withdrawProfileConsent: vi.fn(),
  setProfileRestriction: vi.fn(),
  getPurgeStatus: vi.fn(),
}));
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: api,
}));
const rights = vi.hoisted(() => ({ createMyExport: vi.fn() }));
vi.mock('$lib/api/privacyRights', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacyRights')>()),
  PrivacyRightsApi: rights,
}));

import ProfileConsentPanel from './ProfileConsentPanel.svelte';
import { toastStore as toast } from '$stores/app/toast';

const consent = (over: Record<string, unknown> = {}) => ({
  profile_uuid: 'p-1',
  state: 'unspecified',
  restricted: false,
  consent_required: true,
  sharing_consent_required: false,
  notice_key: 'us-biometric-release',
  notice_outdated: false,
  current_record: null,
  records: [],
  ...over,
});
const notice = (version: string, sha: string) => ({
  key: 'us-biometric-release',
  version,
  sha256: sha.repeat(64).slice(0, 64),
  title: 'US release',
  purpose: 'p',
  markdown: 'text',
  source: 'built_in',
  locale: 'en',
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
  api.getProfileConsent.mockResolvedValue(consent());
  api.listNotices.mockResolvedValue([notice('1', 'a')]);
});

const mount = () => render(ProfileConsentPanel, { profileUuid: 'p-1', profileName: 'Ada' });

describe('granting', () => {
  it('records the consent against the notice version and hash the person saw', async () => {
    api.grantProfileConsent.mockResolvedValue({});
    mount();
    const record = await screen.findByTestId('profile-consent-record-button');
    expect(record).toBeDisabled(); // the person must confirm they read the notice
    await fireEvent.click(screen.getByLabelText('privacyData.profile.confirmRead'));
    await fireEvent.click(record);
    await waitFor(() =>
      expect(api.grantProfileConsent).toHaveBeenCalledWith('p-1', {
        purpose: 'cross_recording_identification',
        method: 'subject_self',
        notice: { key: 'us-biometric-release', version: '1', sha256: 'a'.repeat(64) },
        evidence_reference: undefined,
      })
    );
    // The state is read again so the badge shows what the server now holds.
    await waitFor(() => expect(api.getProfileConsent).toHaveBeenCalledTimes(2));
  });

  it('fetches the notice again when it changed while the panel was open', async () => {
    api.grantProfileConsent.mockRejectedValue({
      response: { status: 409, data: { detail: { code: 'consent_notice_outdated' } } },
    });
    mount();
    await fireEvent.click(await screen.findByLabelText('privacyData.profile.confirmRead'));
    api.listNotices.mockResolvedValue([notice('2', 'b')]);
    await fireEvent.click(screen.getByTestId('profile-consent-record-button'));
    expect(await screen.findByTestId('profile-consent-error')).toHaveTextContent(
      'privacyData.error.noticeOutdated'
    );
    expect(api.listNotices).toHaveBeenCalledTimes(2);
    // The new text must be confirmed again before it can be sent.
    expect(screen.getByTestId('profile-consent-record-button')).toBeDisabled();
    expect(screen.getByText('privacyData.notices.version')).toBeInTheDocument();
  });

  it('asks for the evidence reference only for a written release', async () => {
    mount();
    await screen.findByTestId('profile-consent-grant');
    expect(screen.queryByText('privacyData.profile.evidence')).toBeNull();
    await fireEvent.change(screen.getByRole('combobox'), {
      target: { value: 'written_release_on_file' },
    });
    expect(screen.getByText('privacyData.profile.evidence')).toBeInTheDocument();
  });
});

describe('withdrawing', () => {
  beforeEach(() => api.getProfileConsent.mockResolvedValue(consent({ state: 'granted' })));

  it('needs the box ticked and the word typed, then follows the purge to its report', async () => {
    api.withdrawProfileConsent.mockResolvedValue({
      consent_record_uuid: 'c-1',
      purge_task_id: 'task-9',
    });
    api.getPurgeStatus.mockResolvedValue({
      task_id: 'task-9',
      status: 'completed',
      counts: { postgres: { voiceprints: 2 }, opensearch: { speaker_docs_deleted: 3 } },
      residual: {},
      residual_ok: true,
      residual_unverified: [],
      audit: [],
    });
    mount();
    await fireEvent.click(await screen.findByTestId('profile-withdraw-open'));
    const confirm = await screen.findByTestId('withdraw-confirm');
    expect(confirm).toBeDisabled();
    await fireEvent.input(screen.getByRole('textbox'), { target: { value: 'WITHDRA' } });
    await fireEvent.click(
      screen.getByRole('checkbox', { name: 'privacyData.withdraw.understand' })
    );
    expect(confirm).toBeDisabled();
    await fireEvent.input(screen.getByRole('textbox'), { target: { value: 'WITHDRAW' } });
    expect(confirm).not.toBeDisabled();
    await fireEvent.click(confirm);

    await waitFor(() => expect(api.withdrawProfileConsent).toHaveBeenCalledWith('p-1'));
    expect(await screen.findByTestId('purge-results')).toBeInTheDocument();
    expect(api.getPurgeStatus).toHaveBeenCalledWith('task-9');
  });

  it('tells the person to repeat when the withdrawal was saved but the purge was not queued', async () => {
    api.withdrawProfileConsent.mockRejectedValue({ response: { status: 503 } });
    mount();
    await fireEvent.click(await screen.findByTestId('profile-withdraw-open'));
    await fireEvent.click(
      await screen.findByRole('checkbox', { name: 'privacyData.withdraw.understand' })
    );
    await fireEvent.input(screen.getByRole('textbox'), { target: { value: 'WITHDRAW' } });
    await fireEvent.click(screen.getByTestId('withdraw-confirm'));
    expect(await screen.findByTestId('withdraw-error')).toHaveTextContent(
      'privacyData.withdraw.notQueued'
    );
    // The same request can be sent again.
    expect(screen.getByTestId('withdraw-confirm')).not.toBeDisabled();
  });
});

describe('restricting and exporting', () => {
  it('restricts, then shows the lifted control from the server state', async () => {
    api.setProfileRestriction.mockResolvedValue({ restricted: true });
    mount();
    api.getProfileConsent.mockResolvedValue(consent({ restricted: true }));
    await fireEvent.click(await screen.findByTestId('profile-restrict'));
    await waitFor(() => expect(api.setProfileRestriction).toHaveBeenCalledWith('p-1', true));
    expect(await screen.findByText('privacyData.profile.unrestrict')).toBeInTheDocument();
  });

  it('queues a profile export', async () => {
    rights.createMyExport.mockResolvedValue({});
    mount();
    await fireEvent.click(await screen.findByTestId('profile-export'));
    await waitFor(() => expect(rights.createMyExport).toHaveBeenCalledWith('profile', 'p-1'));
    expect(toast.success).toHaveBeenCalledWith('privacyData.profile.exportQueued');
  });

  it('explains a profile that is not the caller to manage instead of showing controls', async () => {
    api.getProfileConsent.mockRejectedValue({ response: { status: 404 } });
    mount();
    expect(await screen.findByTestId('profile-consent-unavailable')).toBeInTheDocument();
    expect(screen.queryByTestId('profile-restrict')).toBeNull();
  });
});
