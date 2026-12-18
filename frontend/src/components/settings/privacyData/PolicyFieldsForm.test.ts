/**
 * The settings form (issue #1132): only the keys the person changed are sent, the server's refusal
 * is shown in its own words and leaves the draft, and a saved policy replaces the draft.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
const api = vi.hoisted(() => ({ updatePolicy: vi.fn() }));
vi.mock('$lib/api/privacy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/privacy')>()),
  PrivacyApi: api,
}));

import PolicyFieldsForm from './PolicyFieldsForm.svelte';
import { POLICY_FIELDS, RETENTION_FIELDS } from '$lib/settings/privacyPolicyFields';
import { toastStore as toast } from '$stores/app/toast';

const settings = {
  profile_consent_required: false,
  profile_sharing_consent_required: false,
  voiceprint_lawful_basis: 'consent',
  upload_notice_key: 'voiceprint-upload-statement',
  profile_notice_key: 'us-biometric-release',
  dsr_response_days: 30,
  export_self_service_enabled: true,
  voiceprint_retention_months: 0,
  profile_inactivity_expiry_days: 0,
  profile_expiry_action: 'erase_voiceprints',
  consent_record_retention_days: 0,
  dsr_log_retention_days: 0,
  export_retention_hours: 72,
};
const policy = (over: Record<string, unknown> = {}) =>
  ({ settings: { ...settings, ...over } }) as never;

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

describe('PolicyFieldsForm', () => {
  it('sends only the changed key and adopts the policy the server returns', async () => {
    api.updatePolicy.mockResolvedValue(policy({ dsr_response_days: 45 }));
    const { rerender } = render(PolicyFieldsForm, {
      policy: policy(),
      fields: POLICY_FIELDS,
      formId: 'p',
    });
    const save = screen.getByText('common.save') as HTMLButtonElement;
    expect(save.disabled).toBe(true);

    await fireEvent.input(document.getElementById('p-dsr_response_days')!, {
      target: { value: '45' },
    });
    expect(save.disabled).toBe(false);
    await fireEvent.click(save);

    await waitFor(() => expect(api.updatePolicy).toHaveBeenCalledWith({ dsr_response_days: 45 }));
    await waitFor(() => expect(toast.success).toHaveBeenCalled());
    // The parent hands the saved policy back down (the form emits `saved`): nothing is left to save.
    await rerender({ policy: policy({ dsr_response_days: 45 }) });
    await waitFor(() => expect(save.disabled).toBe(true));
    expect((document.getElementById('p-dsr_response_days') as HTMLInputElement).value).toBe('45');
  });

  it('sends a switch and a choice as the values the person picked', async () => {
    api.updatePolicy.mockResolvedValue(policy());
    render(PolicyFieldsForm, { policy: policy(), fields: POLICY_FIELDS, formId: 'p' });
    await fireEvent.click(document.getElementById('p-profile_consent_required')!);
    await fireEvent.change(document.getElementById('p-voiceprint_lawful_basis')!, {
      target: { value: 'explicit_consent' },
    });
    await fireEvent.click(screen.getByText('common.save'));
    await waitFor(() =>
      expect(api.updatePolicy).toHaveBeenCalledWith({
        profile_consent_required: true,
        voiceprint_lawful_basis: 'explicit_consent',
      })
    );
  });

  it('shows the refusal in the server words and keeps the draft', async () => {
    api.updatePolicy.mockRejectedValue({
      response: { status: 422, data: { detail: { code: 'out_of_range', key: 'x' } } },
    });
    render(PolicyFieldsForm, { policy: policy(), fields: RETENTION_FIELDS, formId: 'r' });
    const input = document.getElementById('r-export_retention_hours') as HTMLInputElement;
    await fireEvent.input(input, { target: { value: '9999' } });
    await fireEvent.click(screen.getByText('common.save'));
    expect(await screen.findByTestId('policy-fields-error')).toHaveTextContent(
      'privacyData.error.outOfRange'
    );
    expect(input.value).toBe('9999');
  });

  it('discards the draft on request', async () => {
    render(PolicyFieldsForm, { policy: policy(), fields: POLICY_FIELDS, formId: 'p' });
    const input = document.getElementById('p-dsr_response_days') as HTMLInputElement;
    await fireEvent.input(input, { target: { value: '60' } });
    await fireEvent.click(screen.getByText('privacyData.discard'));
    expect(input.value).toBe('30');
  });
});
