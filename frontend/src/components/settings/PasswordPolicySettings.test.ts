import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', () => ({
  // Identity translator with the params appended, so queries match on key and values.
  t: {
    subscribe: (
      run: (value: (key: string, params?: Record<string, unknown>) => string) => void
    ) => {
      run((key, params) => (params ? `${key} ${JSON.stringify(params)}` : key));
      return () => {};
    },
  },
}));

vi.mock('$lib/auth/passwordPolicy', () => ({ fetchPasswordPolicy: vi.fn() }));
vi.mock('$lib/api/authConfig', () => ({ AuthConfigApi: { getPasswordTierPresets: vi.fn() } }));

import { fetchPasswordPolicy } from '$lib/auth/passwordPolicy';
import { AuthConfigApi } from '$lib/api/authConfig';
import PasswordPolicySettings from './PasswordPolicySettings.svelte';

const mockedFetch = vi.mocked(fetchPasswordPolicy);

const preset = { is_preset: true, max_length: 128, history_count: 0, max_age_days: 0 };
const noComposition = {
  require_uppercase: false,
  require_lowercase: false,
  require_digit: false,
  require_special: false,
  min_age_hours: 0,
  blocklist_enabled: true,
  blocklist_default: true,
};
const stored = {
  is_preset: false,
  min_length: 12,
  min_length_with_mfa: 12,
  max_length: 0,
  require_uppercase: true,
  require_lowercase: true,
  require_digit: true,
  require_special: true,
  history_count: 24,
  max_age_days: 60,
  min_age_hours: 24,
  blocklist_enabled: false,
  blocklist_default: false,
};
/** What the server answers for the coded defaults (`auth.password_policy.tier_rules`). */
const TIER_PRESETS = {
  basic: { ...preset, ...noComposition, min_length: 8, min_length_with_mfa: 8 },
  standard: { ...preset, ...noComposition, min_length: 15, min_length_with_mfa: 8 },
  hardened: stored,
  custom: stored,
};

function formData(overrides: Record<string, unknown> = {}) {
  return {
    password_policy_profile: 'hardened',
    password_min_length: 12,
    password_max_length: 0,
    password_require_uppercase: true,
    password_require_lowercase: true,
    password_require_digit: true,
    password_require_special: true,
    password_history_count: 24,
    password_max_age_days: 60,
    password_min_age_hours: 24,
    password_blocklist_enabled: '',
    password_hibp_enabled: false,
    password_policy_enabled: true,
    ...overrides,
  };
}

const rules = () => screen.getByTestId('password-tier-rules').textContent ?? '';

describe('PasswordPolicySettings tier picker', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedFetch.mockRejectedValue(new Error('offline'));
    vi.mocked(AuthConfigApi.getPasswordTierPresets).mockResolvedValue(TIER_PRESETS);
  });

  it('offers exactly the four tiers and selects the stored one', () => {
    render(PasswordPolicySettings, { data: formData({ password_policy_profile: 'standard' }) });
    const radios = screen.getAllByRole('radio') as HTMLInputElement[];
    expect(radios.map((r) => r.value)).toEqual(['basic', 'standard', 'hardened', 'custom']);
    expect(radios.find((r) => r.checked)?.value).toBe('standard');
  });

  it.each([
    ['nist', 'standard'],
    ['stig', 'hardened'],
  ])('shows the old name %s as the %s tier', (stored, tier) => {
    render(PasswordPolicySettings, { data: formData({ password_policy_profile: stored }) });
    const checked = (screen.getAllByRole('radio') as HTMLInputElement[]).find((r) => r.checked);
    expect(checked?.value).toBe(tier);
  });

  it('switching to Basic previews 8 characters, no composition, no expiry', async () => {
    render(PasswordPolicySettings, { data: formData() });
    await waitFor(() => expect(rules()).toContain('"min":12'));
    expect(rules()).toContain('rule.composition');

    await fireEvent.click(screen.getByRole('radio', { name: /basic\.name/ }));

    expect(rules()).toContain('"min":8');
    expect(rules()).toContain('rule.noComposition');
    expect(rules()).toContain('rule.noExpiry');
    expect(rules()).toContain('rule.noHistory');
  });

  it('Standard previews 15 characters (8 with MFA) and hides the individual values', async () => {
    render(PasswordPolicySettings, { data: formData() });
    await fireEvent.click(screen.getByRole('radio', { name: /standard\.name/ }));
    await waitFor(() => expect(rules()).toContain('"single":15'));
    expect(rules()).toContain('"withMfa":8');
    expect(rules()).toContain('rule.blocklistOn');
    expect(screen.queryByLabelText('settings.localAuth.passwordExpiry')).toBeNull();
    expect(screen.queryByLabelText('settings.localAuth.minPasswordLength')).toBeNull();
  });

  it('Hardened shows the stored values read-only', async () => {
    render(PasswordPolicySettings, { data: formData() });
    await waitFor(() => expect(rules()).toContain('"min":12'));
    expect(screen.getByLabelText('settings.localAuth.minPasswordLength')).toBeDisabled();
    expect(screen.getByLabelText('settings.localAuth.passwordExpiry')).toBeDisabled();
  });

  it('Custom makes every value editable and previews the edit', async () => {
    render(PasswordPolicySettings, { data: formData({ password_policy_profile: 'custom' }) });
    await waitFor(() => expect(rules()).toContain('"min":12'));
    const minLength = screen.getByLabelText('settings.localAuth.minPasswordLength');
    expect(minLength).toBeEnabled();
    expect(screen.getByLabelText('settings.localAuth.passwordExpiry')).toBeEnabled();

    await fireEvent.input(minLength, { target: { value: '9' } });
    expect(rules()).toContain('"min":9');
  });

  it('tells the admin when the maximum length is below the minimum', async () => {
    render(PasswordPolicySettings, { data: formData({ password_policy_profile: 'custom' }) });
    await fireEvent.input(screen.getByLabelText('settings.passwordTier.maxLength'), {
      target: { value: '10' },
    });
    expect(screen.getByRole('alert')).toHaveTextContent('settings.passwordTier.lengthConflict');
  });

  it('previews a preset with the rules the server sends, not a copy of its own', async () => {
    vi.mocked(AuthConfigApi.getPasswordTierPresets).mockResolvedValue({
      ...TIER_PRESETS,
      basic: { ...TIER_PRESETS.basic, min_length: 10, min_length_with_mfa: 10 },
    });
    render(PasswordPolicySettings, { data: formData({ password_policy_profile: 'basic' }) });
    await waitFor(() => expect(rules()).toContain('"min":10'));
  });

  it('is inert while local login is off', () => {
    render(PasswordPolicySettings, { data: formData(), disabled: true });
    for (const radio of screen.getAllByRole('radio')) expect(radio).toBeDisabled();
  });
});

describe('PasswordPolicySettings breached-password list status', () => {
  beforeEach(() => {
    vi.mocked(AuthConfigApi.getPasswordTierPresets).mockResolvedValue(TIER_PRESETS);
  });

  const policy = (status: Record<string, unknown>) =>
    ({ min_length: 12, blocklist_status: status }) as never;

  it('says so, with the install command, when no list is installed', async () => {
    mockedFetch.mockResolvedValue(
      policy({ installed: false, entries: 0, source: 'default', retrieved: null })
    );
    render(PasswordPolicySettings, { data: formData() });
    const status = await screen.findByTestId('blocklist-status');
    expect(status).toHaveTextContent('settings.passwordTier.listMissing');
    expect(status).toHaveTextContent('./opentranscribe.sh download-models password-blocklist');
  });

  it('does not promise the check in the rules preview while the list is missing', async () => {
    mockedFetch.mockResolvedValue(
      policy({ installed: false, entries: 0, source: 'default', retrieved: null })
    );
    render(PasswordPolicySettings, { data: formData({ password_policy_profile: 'standard' }) });
    await screen.findByTestId('blocklist-status');
    await waitFor(() => expect(rules()).toContain('rule.blocklistOff'));
    expect(rules()).not.toContain('rule.blocklistOn');
  });

  it('shows the size and date of an installed list', async () => {
    mockedFetch.mockResolvedValue(
      policy({ installed: true, entries: 100000, source: 'default', retrieved: '2026-10-01' })
    );
    render(PasswordPolicySettings, { data: formData() });
    const status = await screen.findByTestId('blocklist-status');
    await waitFor(() => expect(status).toHaveTextContent('listInstalledDated'));
    expect(status).toHaveTextContent('2026-10-01');
    expect(status).not.toHaveTextContent('download-models');
  });

  it('shows nothing when the status is unknown', async () => {
    mockedFetch.mockRejectedValue(new Error('offline'));
    render(PasswordPolicySettings, { data: formData() });
    await waitFor(() => expect(mockedFetch).toHaveBeenCalled());
    expect(screen.queryByTestId('blocklist-status')).toBeNull();
  });
});
