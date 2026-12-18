import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mockResend = vi.hoisted(() => vi.fn());
const mockToast = vi.hoisted(() => ({ error: vi.fn() }));
vi.mock('$lib/api/invitations', () => ({ resendEmailVerification: mockResend }));
vi.mock('$stores/toast', () => ({ toastStore: mockToast }));
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import EmailNotVerifiedPanel from './EmailNotVerifiedPanel.svelte';

describe('EmailNotVerifiedPanel', () => {
  beforeEach(() => vi.clearAllMocks());

  it('asks for an address before resending', async () => {
    const { getByText } = render(EmailNotVerifiedPanel, { email: '  ' });
    await fireEvent.click(getByText('auth.verifyEmail.resend'));
    expect(mockToast.error).toHaveBeenCalledWith('auth.emailRequired');
    expect(mockResend).not.toHaveBeenCalled();
  });

  it('renders the constant server message verbatim as a status', async () => {
    mockResend.mockResolvedValue({ message: 'If that address exists, a link was sent.' });
    const { getByText, getByRole } = render(EmailNotVerifiedPanel, { email: 'a@b.test' });
    await fireEvent.click(getByText('auth.verifyEmail.resend'));
    await waitFor(() => expect(getByRole('status').textContent).toContain('If that address'));
    expect(mockResend).toHaveBeenCalledWith('a@b.test');
  });

  it('shows the generic unavailable text when the request fails', async () => {
    mockResend.mockRejectedValue(new Error('429'));
    const { getByText, getByRole } = render(EmailNotVerifiedPanel, { email: 'a@b.test' });
    await fireEvent.click(getByText('auth.verifyEmail.resend'));
    await waitFor(() =>
      expect(getByRole('status').textContent).toContain('auth.verifyEmail.resendUnavailable')
    );
  });

  it('tells the page when the user goes back', async () => {
    const onDismiss = vi.fn();
    const { getByText } = render(EmailNotVerifiedPanel, {
      props: { email: 'a@b.test' },
      events: { dismiss: onDismiss },
    });
    await fireEvent.click(getByText('auth.backToLogin'));
    expect(onDismiss).toHaveBeenCalled();
  });
});
