/**
 * `UploadStepSpeakers.svelte` only collects the voice-identification consent: speakers are
 * detected automatically, so there is no count or range input to render.
 *
 * `$t` is left unmocked: i18next is uninitialised here, so `$t('key')` returns the raw key.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

// The step asks the server which consent notice applies; none here (consent not required).
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: { getMyConsent: vi.fn().mockResolvedValue({ upload_consent_required: false }) },
}));

import UploadStepSpeakers from './UploadStepSpeakers.svelte';

describe('UploadStepSpeakers', () => {
  it('renders the consent checkbox and no speaker-count inputs', () => {
    const { container } = render(UploadStepSpeakers);
    expect(container.querySelector('[data-testid="voiceprint-consent"]')).not.toBeNull();
    expect(container.querySelectorAll('input[type="number"]')).toHaveLength(0);
    expect(container.querySelectorAll('input')).toHaveLength(1);
  });

  it('reflects the bound consent value and toggles it', async () => {
    const { container } = render(UploadStepSpeakers, { props: { voiceprintConsent: true } });
    const box = container.querySelector('#voiceprint-consent') as HTMLInputElement;
    expect(box.checked).toBe(true);
    await fireEvent.click(box);
    expect(box.checked).toBe(false);
  });
});
