import { describe, it, expect, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/svelte';

const mockLogout = vi.hoisted(() => vi.fn());
const mockClear = vi.hoisted(() => vi.fn());
vi.mock('$stores/auth/auth', () => ({
  logout: mockLogout,
  clearAccountLifecycle: mockClear,
  changeOwnPassword: vi.fn(),
}));
vi.mock('$stores/toast', () => ({ toastStore: { error: vi.fn(), success: vi.fn() } }));
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import AccountLifecyclePanel from './AccountLifecyclePanel.svelte';

describe('AccountLifecyclePanel', () => {
  it('shows the server message for a pending account and signs out on request', async () => {
    const { getByText } = render(AccountLifecyclePanel, {
      code: 'account_pending_approval',
      message: 'Awaiting review',
    });
    expect(getByText('auth.pendingApproval.title')).toBeTruthy();
    expect(getByText('Awaiting review')).toBeTruthy();
    expect(getByText('auth.pendingApproval.hint')).toBeTruthy();
    await fireEvent.click(getByText('nav.logout'));
    expect(mockLogout).toHaveBeenCalled();
  });

  it('falls back to the default description and offers a way back for a rejected account', async () => {
    const { getByText } = render(AccountLifecyclePanel, { code: 'account_rejected' });
    expect(getByText('auth.accountRejected.description')).toBeTruthy();
    await fireEvent.click(getByText('auth.backToLogin'));
    expect(mockClear).toHaveBeenCalled();
  });

  it('treats any other code as an expired account', () => {
    const { getByText } = render(AccountLifecyclePanel, { code: 'account_expired' });
    expect(getByText('auth.accountExpired.title')).toBeTruthy();
  });

  it('renders the forced password change form with the policy bullets', () => {
    const { getByText, container } = render(AccountLifecyclePanel, {
      code: 'password_change_required',
      passwordRequirements: [{ key: 'auth.req.min', params: { n: 15 } }],
    });
    expect(getByText('auth.forcedChange.title')).toBeTruthy();
    expect(container.querySelector('#forced-new-password')).toBeTruthy();
    expect(getByText('auth.req.min')).toBeTruthy();
  });
});
