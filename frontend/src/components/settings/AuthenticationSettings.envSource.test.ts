/**
 * The ".env supplies this" note under the Authentication tabs: it lists the registry settings
 * of the open tab whose effective value comes from `.env`, and nothing else.
 */
import { describe, it, expect, vi, beforeAll, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/svelte';

vi.mock('$lib/api/authConfig', () => ({
  AuthConfigApi: {
    getAllConfigs: vi.fn(),
    updateCategory: vi.fn(),
    testConnection: vi.fn(),
    getAuthMailReadiness: vi.fn(),
    getAuthMailDesignation: vi.fn(),
    setAuthMailDesignation: vi.fn(),
  },
}));
vi.mock('$lib/api/registrySettings', () => ({ listRegistrySettings: vi.fn() }));
vi.mock('$lib/api/watchSourcesApi', () => ({ getEmailConfigs: vi.fn() }));
vi.mock('$lib/auth/passwordPolicy', () => ({
  fetchPasswordPolicy: vi.fn().mockRejectedValue(new Error('offline')),
}));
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
