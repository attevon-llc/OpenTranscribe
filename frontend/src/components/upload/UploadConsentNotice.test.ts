/**
 * The upload consent notice (issue #1132): shown only while the deployment requires upload consent,
 * it is the notice the server NAMES for the upload, and the (key, version, sha256) of the text shown
 * is what the upload sends back.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());
const api = vi.hoisted(() => ({ getMyConsent: vi.fn(), listNotices: vi.fn() }));
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: api,
}));

import UploadConsentNotice from './UploadConsentNotice.svelte';
import UploadStepSpeakers from './UploadStepSpeakers.svelte';

const KEYS = ['voiceprint-upload-statement', 'eu-art9-explicit-consent'];

const notice = (key: string) => ({
  key,
  version: '3',
  sha256: 'd'.repeat(64),
  title: `Title ${key}`,
  purpose: 'p',
  markdown: 'Words the person reads',
  source: 'built_in',
  locale: 'en',
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
  api.listNotices.mockResolvedValue([
    notice('voiceprint-upload-statement'),
    notice('eu-art9-explicit-consent'),
  ]);
});

describe('UploadConsentNotice', () => {
  it('shows the notice the server names and offers its text', async () => {
    api.getMyConsent.mockResolvedValue({
      upload_consent_required: true,
      upload_notice_key: KEYS[1],
    });
    render(UploadConsentNotice);
    const box = await screen.findByTestId('upload-consent-notice');
    expect(box).toHaveTextContent('Title eu-art9-explicit-consent');
    expect(screen.getByText('Words the person reads')).toBeInTheDocument();
  });

  it('renders nothing while upload consent is not required', async () => {
    api.getMyConsent.mockResolvedValue({
      upload_consent_required: false,
      upload_notice_key: KEYS[0],
    });
    render(UploadConsentNotice);
    await waitFor(() => expect(api.getMyConsent).toHaveBeenCalled());
    expect(screen.queryByTestId('upload-consent-notice')).toBeNull();
    expect(api.listNotices).not.toHaveBeenCalled();
  });

  it('renders nothing, and does not break the step, when the notice cannot be read', async () => {
    api.getMyConsent.mockRejectedValue(new Error('down'));
    render(UploadStepSpeakers, { props: {} });
    await waitFor(() => expect(api.getMyConsent).toHaveBeenCalled());
    expect(screen.queryByTestId('upload-consent-notice')).toBeNull();
    expect(screen.getByTestId('voiceprint-consent')).toBeInTheDocument();
  });
});
