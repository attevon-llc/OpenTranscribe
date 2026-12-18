import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mockVerify = vi.hoisted(() => vi.fn());
const mockToast = vi.hoisted(() => ({ error: vi.fn() }));
vi.mock('$stores/auth/auth', () => ({ verifyMFA: mockVerify }));
vi.mock('$stores/toast', () => ({ toastStore: mockToast }));
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import MfaChallengeForm from './MfaChallengeForm.svelte';

describe('MfaChallengeForm', () => {
  beforeEach(() => vi.clearAllMocks());

  it('refuses an empty code without calling the server', async () => {
    const { getByText } = render(MfaChallengeForm, { mfaToken: 'half' });
    await fireEvent.click(getByText('auth.mfaVerify'));
    expect(mockToast.error).toHaveBeenCalledWith('auth.mfaCodeRequired');
    expect(mockVerify).not.toHaveBeenCalled();
  });

  it('verifies with the half-token and announces success', async () => {
    mockVerify.mockResolvedValue({ success: true });
    const onSuccess = vi.fn();
    const { getByText, container } = render(MfaChallengeForm, {
      props: { mfaToken: 'half' },
      events: { success: onSuccess },
    });
    await fireEvent.input(container.querySelector('#mfaCode') as HTMLInputElement, {
      target: { value: '123456' },
    });
    await fireEvent.click(getByText('auth.mfaVerify'));
    await waitFor(() => expect(onSuccess).toHaveBeenCalled());
    expect(mockVerify).toHaveBeenCalledWith('half', '123456', false);
  });

  it('switches to a backup code and back to the authenticator app', async () => {
    const { getByText } = render(MfaChallengeForm, { mfaToken: 'half' });
    await fireEvent.click(getByText('auth.useBackupCode'));
    expect(getByText('auth.mfaEnterBackupCode')).toBeTruthy();
    await fireEvent.click(getByText('auth.useAuthenticatorApp'));
    expect(getByText('auth.mfaEnterCode')).toBeTruthy();
  });

  it('keeps the form and clears the code when the server rejects it', async () => {
    mockVerify.mockResolvedValue({ success: false, message: 'nope' });
    const { getByText, container } = render(MfaChallengeForm, { mfaToken: 'half' });
    const input = container.querySelector('#mfaCode') as HTMLInputElement;
    await fireEvent.input(input, { target: { value: '000000' } });
    await fireEvent.click(getByText('auth.mfaVerify'));
    await waitFor(() => expect(mockToast.error).toHaveBeenCalledWith('nope'));
    expect(input.value).toBe('');
  });
});
