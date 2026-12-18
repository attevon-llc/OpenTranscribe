/**
 * RegistryFields: the field for a moved setting shows its effective value and source, Save stores
 * the value (PUT) and "use default" clears it (DELETE) through the registry client.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
const api = vi.hoisted(() => ({
  listRegistrySettings: vi.fn(),
  updateRegistrySetting: vi.fn(),
  removeRegistrySetting: vi.fn(),
}));
vi.mock('$lib/api/registrySettings', () => api);
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/toast', () => ({ toastStore: toast }));

import RegistryFields from './RegistryFields.svelte';

const item = (over: Record<string, unknown> = {}) => ({
  env_name: 'SEARCH_RRF_WINDOW_SIZE',
  store: 'system_settings',
  key: 'search.rrf_window_size',
  page: 'search',
  area: 'search',
  editable: true,
  sensitive: false,
  source: 'env',
  value: 500,
  is_set: true,
  ...over,
});

beforeEach(() => vi.clearAllMocks());

describe('RegistryFields', () => {
  it('stores the edited value and reports the new source', async () => {
    api.listRegistrySettings.mockResolvedValue([item()]);
    api.updateRegistrySetting.mockResolvedValue(item({ source: 'database', value: 300 }));
    const view = render(RegistryFields, { names: ['SEARCH_RRF_WINDOW_SIZE'] });
    const input = (await view.findByLabelText('SEARCH_RRF_WINDOW_SIZE')) as HTMLInputElement;
    expect(view.getByText('settings.registry.source.env')).toBeTruthy();
    await fireEvent.input(input, { target: { value: '300' } });
    await fireEvent.click(view.getByRole('button', { name: 'common.save' }));
    await waitFor(() =>
      expect(api.updateRegistrySetting).toHaveBeenCalledWith('SEARCH_RRF_WINDOW_SIZE', 300)
    );
    expect(await view.findByText('settings.registry.source.database')).toBeTruthy();
  });

  it('clears a stored value and hides the control for a value that is not stored', async () => {
    api.listRegistrySettings.mockResolvedValue([item({ source: 'database' })]);
    api.removeRegistrySetting.mockResolvedValue(item({ source: 'default', value: 500 }));
    const view = render(RegistryFields, { names: ['SEARCH_RRF_WINDOW_SIZE'] });
    await fireEvent.click(
      await view.findByRole('button', { name: 'settings.registry.useDefault' })
    );
    await waitFor(() =>
      expect(api.removeRegistrySetting).toHaveBeenCalledWith('SEARCH_RRF_WINDOW_SIZE')
    );
    await waitFor(() =>
      expect(view.queryByRole('button', { name: 'settings.registry.useDefault' })).toBeNull()
    );
  });

  it('renders nothing when the registry cannot be read', async () => {
    api.listRegistrySettings.mockRejectedValue(new Error('403'));
    const view = render(RegistryFields, { names: ['SEARCH_RRF_WINDOW_SIZE'] });
    await waitFor(() => expect(api.listRegistrySettings).toHaveBeenCalled());
    expect(view.queryByTestId('registry-fields')).toBeNull();
  });
});
