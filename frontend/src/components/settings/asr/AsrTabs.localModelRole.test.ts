import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/svelte';

vi.mock('$lib/api/asrSettings', () => ({
  ASRSettingsApi: {
    getProviders: vi.fn().mockResolvedValue({ providers: [] }),
    getSettings: vi.fn().mockResolvedValue({
      configurations: [],
      shared_configurations: [],
      active_configuration_id: undefined,
      total: 0,
    }),
    getActiveLocalModel: vi.fn().mockResolvedValue({
      active_model: 'large-v3-turbo',
      source: 'environment',
      available_models: [{ short_name: 'large-v3-turbo' }, { short_name: 'small' }],
      model_info: {
        display_name: 'Large v3 Turbo',
        description: 'd',
        supports_diarization: true,
        supports_translation: false,
        language_support: 'english_optimized',
      },
    }),
    getStatus: vi.fn().mockResolvedValue({ deployment_mode: 'full' }),
    setLocalModel: vi.fn(),
  },
}));

vi.mock('$lib/api/asrProviderPolicy', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/asrProviderPolicy')>()),
  getProviderPolicy: vi.fn().mockResolvedValue({ providers: [], users_may_add_own_keys: true }),
}));

vi.mock('$lib/api/localModels', async () =>
  (await import('$testMocks/asrMocks')).localModelsApiMock()
);

vi.mock('$lib/api/transcriptionSettings', async () =>
  (await import('$testMocks/asrMocks')).transcriptionSettingsApiMock()
);

vi.mock('$stores/toast', async () => (await import('$testMocks/serviceMocks')).toastStoreMock());

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).keyColonVarsLocale()
);

import ASRSettings from './AsrTabsTestHost.svelte';
import { getLocalModelCatalog } from '$lib/api/localModels';

describe('ASRSettings - local model library by role', () => {
  beforeEach(() => vi.clearAllMocks());

  it('gives a plain admin no library (its tab is locked) and requests nothing from it', async () => {
    render(ASRSettings, { props: { isAdmin: true, isSuperAdmin: false } });
    expect(await screen.findByText('settings.asrProvider.capEnglishOptimized')).toBeInTheDocument();
    expect(screen.queryByTestId('local-model-library')).toBeNull();
    expect(getLocalModelCatalog).not.toHaveBeenCalled();
  });

  it('loads the catalog for a super admin', async () => {
    render(ASRSettings, { props: { isAdmin: true, isSuperAdmin: true } });
    expect(await screen.findByTestId('local-model-tiny')).toBeInTheDocument();
    expect(getLocalModelCatalog).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('local-model-locked-hint')).toBeNull();
  });

  it('never shows the library to a plain user', async () => {
    render(ASRSettings, { props: { isAdmin: false } });
    expect(await screen.findByText('settings.asrProvider.capEnglishOptimized')).toBeInTheDocument();
    expect(screen.queryByTestId('local-model-library')).toBeNull();
    expect(getLocalModelCatalog).not.toHaveBeenCalled();
  });

  it('translates the language-support badge', async () => {
    render(ASRSettings, { props: { isAdmin: false } });
    expect(await screen.findByText('settings.asrProvider.capEnglishOptimized')).toBeInTheDocument();
    expect(screen.queryByText('English optimized')).toBeNull();
  });
});
