/**
 * Local auth settings. The panel writes only the key names the backend reads, defaults to the
 * backend's own coded defaults, and warns before a save the server would refuse
 * (self-registration needs local login). The password policy block has its own suite and is
 * stubbed here.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);
vi.mock('./PasswordPolicySettings.svelte', async () => ({
  default: (await import('$testMocks/EmptyComponent.svelte')).default,
}));

import LocalAuthSettings from './LocalAuthSettings.svelte';
import { defined } from '$testMocks/defined';

const saveButton = () => screen.getByRole('button', { name: 'Save Configuration' });

function mount(config: Record<string, unknown> = {}) {
  const save = vi.fn();
  const change = vi.fn();
  render(LocalAuthSettings, { props: { config }, events: { save, change } } as never);
  return { save, change };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('LocalAuthSettings', () => {
  it('saves the backend defaults when the config is empty', async () => {
    const { save } = mount();

    await fireEvent.click(saveButton());

    expect(save).toHaveBeenCalledTimes(1);
    const sent = defined(save.mock.calls[0])[0].detail;
    expect(sent).toMatchObject({
      local_enabled: true,
      allow_registration: true,
      require_email_verification: false,
      require_account_approval: false,
      password_min_length: 12,
      password_history_count: 24,
      mfa_enabled: false,
      account_lockout_threshold: 5,
      account_lockout_duration_minutes: 15,
      rate_limit_auth_per_minute: 10,
    });
    // The frontend-only aliases that the backend never read must not come back.
    expect(sent).not.toHaveProperty('max_login_attempts');
    expect(sent).not.toHaveProperty('password_require_numbers');
  });

  it('shows the stored value instead of the default, including a stored false', async () => {
    const { save } = mount({ local_enabled: false, account_lockout_threshold: 9 });

    await fireEvent.click(saveButton());

    const sent = defined(save.mock.calls[0])[0].detail;
    expect(sent.local_enabled).toBe(false);
    expect(sent.account_lockout_threshold).toBe(9);
  });

  it('reports a change to the parent so the section is marked dirty', async () => {
    const { change } = mount();

    await fireEvent.click(screen.getByLabelText('Require administrator approval for new accounts'));

    expect(change).toHaveBeenCalled();
  });

  it('puts an edit into the saved payload', async () => {
    const { save } = mount();

    await fireEvent.click(screen.getByLabelText('Require administrator approval for new accounts'));
    await fireEvent.click(saveButton());

    expect(defined(save.mock.calls[0])[0].detail.require_account_approval).toBe(true);
    expect(
      screen.getByText(/New accounts can authenticate but reach nothing until an administrator/)
    ).toBeInTheDocument();
  });

  it('warns that self-registration cannot stay on while local login is off', async () => {
    mount({ allow_registration: true });
    expect(screen.queryByRole('alert')).toBeNull();

    await fireEvent.click(screen.getByLabelText('Enable Local (Username/Password) Authentication'));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'cannot be enabled while local authentication is off'
    );
  });

  it('shows the MFA options only once TOTP is enabled', async () => {
    mount();
    expect(screen.queryByLabelText('Require MFA for all users')).toBeNull();

    await fireEvent.click(screen.getByLabelText('Enable TOTP-based MFA'));

    await waitFor(() =>
      expect(screen.getByLabelText('Require MFA for all users')).toBeInTheDocument()
    );
  });

  it('shows the lockout thresholds only while lockout is enabled', async () => {
    mount();
    expect(screen.getByLabelText('Max Login Attempts')).toBeInTheDocument();

    await fireEvent.click(screen.getByLabelText('Enable account lockout'));

    await waitFor(() => expect(screen.queryByLabelText('Max Login Attempts')).toBeNull());
  });

  it('saves an edited lockout threshold', async () => {
    const { save } = mount();

    await fireEvent.input(screen.getByLabelText('Max Login Attempts'), { target: { value: '8' } });
    await fireEvent.click(saveButton());

    expect(defined(save.mock.calls[0])[0].detail.account_lockout_threshold).toBe(8);
  });
});
