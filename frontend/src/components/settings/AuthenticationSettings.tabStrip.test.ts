/**
 * What the Authentication tab strip shows about tabs the admin has not opened.
 *
 * The attention dot on the "Auth Email" tab (issue #1240): the tab's panel is a lazy chunk that
 * only loads when it is opened, so a dot that waited for the panel would not appear until the
 * admin had already clicked into the problem. The strip therefore reads the readiness itself on
 * mount, and takes the panel's own saves back through `on:change` so the dot clears the moment
 * it is fixed.
 *
 * The ".env supplies this" note under the tabs: it lists the registry settings of the open tab
 * whose effective value comes from `.env`, and nothing else.
 */ import { describe, it, expect, vi, beforeAll, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/svelte';

const authSettings = await vi.hoisted(() => import('$testMocks/authSettingsMocks'));

vi.mock('$lib/api/authConfig', () => authSettings.authConfigApiMock());

vi.mock('$lib/api/registrySettings', () => authSettings.emptyRegistrySettingsMock());
vi.mock('$lib/api/watchSourcesApi', () => authSettings.emailConfigsMock());

vi.mock('$lib/auth/passwordPolicy', () => authSettings.offlinePasswordPolicyMock());

vi.mock('$stores/toast');

vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import { AuthConfigApi } from '$lib/api/authConfig';
import { listRegistrySettings } from '$lib/api/registrySettings';
import { getEmailConfigs } from '$lib/api/watchSourcesApi';
import AuthenticationSettings from './AuthenticationSettings.svelte';
import { clearSectionData } from '$lib/settings/sectionData';
import { authTabLoaders } from '$lib/settings/sectionLoaders';

const item = (env_name: string, page: string, source: 'env' | 'database' | 'default') => ({
  env_name,
  page,
  area: 'authentication',
  source,
});

const UUID = '019ec90a-1b2c-7def-8000-00000000ee01';
const DOT = { name: 'authMailNotice.tabAttention' };

function answer(overrides: Record<string, unknown> = {}) {
  return {
    config_uuid: null,
    config_name: null,
    provider: null,
    is_enabled: null,
    resolves: false,
    status: 'not_designated',
    env_smtp_configured: false,
    deliverable: false,
    verification_required: false,
    ...overrides,
  };
}

describe('Auth Email tab attention dot', () => {
  beforeAll(async () => {
    await authTabLoaders.local();
    await authTabLoaders.mail();
  }, 120_000);

  beforeEach(() => {
    vi.clearAllMocks();
    clearSectionData();
    vi.mocked(AuthConfigApi.getAllConfigs).mockResolvedValue({ local: [] } as never);
    vi.mocked(getEmailConfigs).mockResolvedValue([
      { uuid: UUID, name: 'Corp relay', provider: 'smtp', is_enabled: true },
    ] as never);
  });

  it('appears on the tab without opening it when auth mail cannot be delivered', async () => {
    vi.mocked(AuthConfigApi.getAuthMailReadiness).mockResolvedValue(answer() as never);
    render(AuthenticationSettings);

    const dot = await screen.findByRole('img', DOT, { timeout: 5000 });
    expect(
      screen.getByRole('tab', { name: /settings\.authentication\.tab\.mail/ })
    ).toContainElement(dot);
    // The panel was never opened: nothing asked for the designation itself.
    expect(AuthConfigApi.getAuthMailDesignation).not.toHaveBeenCalled();
  });

  it.each([
    ['deliverable', answer({ deliverable: true })],
    ['unreadable (403/404/network)', null],
  ])('does not appear when the answer is %s', async (_name, readiness) => {
    vi.mocked(AuthConfigApi.getAuthMailReadiness).mockResolvedValue(readiness as never);
    render(AuthenticationSettings);

    await screen.findByRole('tab', { name: /settings\.authentication\.tab\.mail/ });
    await waitFor(() => expect(AuthConfigApi.getAuthMailReadiness).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 30));
    expect(screen.queryByRole('img', DOT)).toBeNull();
  });

  it('clears as soon as the panel saves a designation that fixes it', async () => {
    vi.mocked(AuthConfigApi.getAuthMailReadiness).mockResolvedValue(answer() as never);
    vi.mocked(AuthConfigApi.getAuthMailDesignation).mockResolvedValue(answer() as never);
    vi.mocked(AuthConfigApi.setAuthMailDesignation).mockResolvedValue(
      answer({
        config_uuid: UUID,
        config_name: 'Corp relay',
        resolves: true,
        status: 'active',
        deliverable: true,
      }) as never
    );
    render(AuthenticationSettings);
    await screen.findByRole('img', DOT, { timeout: 5000 });

    await fireEvent.click(screen.getByRole('tab', { name: /settings\.authentication\.tab\.mail/ }));
    const select = (await screen.findByRole(
      'combobox',
      {},
      { timeout: 5000 }
    )) as HTMLSelectElement;
    await fireEvent.change(select, { target: { value: UUID } });
    await fireEvent.click(screen.getByRole('button', { name: 'common.save' }));

    await waitFor(() => expect(screen.queryByRole('img', DOT)).toBeNull());
  });
});

describe('Authentication .env note', () => {
  beforeAll(async () => {
    await authTabLoaders.local();
    await authTabLoaders.ldap();
  }, 120_000);

  beforeEach(() => {
    vi.clearAllMocks();
    clearSectionData();
    vi.mocked(AuthConfigApi.getAllConfigs).mockResolvedValue({ local: [] } as never);
    vi.mocked(AuthConfigApi.getAuthMailReadiness).mockRejectedValue(new Error('x'));
    vi.mocked(getEmailConfigs).mockResolvedValue([]);
    vi.mocked(listRegistrySettings).mockResolvedValue([
      item('MFA_ENABLED', 'authentication/mfa', 'env'),
      item('LDAP_SERVER', 'authentication/ldap', 'env'),
      item('LDAP_PORT', 'authentication/ldap', 'database'),
    ] as never);
  });

  it("names only the open tab's .env-supplied settings", async () => {
    render(AuthenticationSettings);
    const note = await screen.findByTestId('env-supplied-note');
    expect(note.textContent).toContain('settings.authentication.envSuppliedNote');
    await fireEvent.click(screen.getByRole('tab', { name: 'settings.authentication.tab.ldap' }));
    await waitFor(() => expect(screen.getByTestId('env-supplied-note')).toBeTruthy());
  });

  it('shows no note when nothing on the tab comes from .env', async () => {
    vi.mocked(listRegistrySettings).mockResolvedValue([
      item('MFA_ENABLED', 'authentication/mfa', 'database'),
    ] as never);
    render(AuthenticationSettings);
    await waitFor(() => expect(listRegistrySettings).toHaveBeenCalled());
    expect(screen.queryByTestId('env-supplied-note')).toBeNull();
  });
});
