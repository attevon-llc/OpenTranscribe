import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const asrApi = vi.hoisted(() => ({
  getProviders: vi.fn(),
  getSettings: vi.fn(),
  getActiveLocalModel: vi.fn(),
  getStatus: vi.fn(),
  setActive: vi.fn(),
  clearActive: vi.fn(),
  getProviderDisplayName: (p: string) => p,
}));
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: asrApi }));
const speakerApi = vi.hoisted(() => ({ getTranscriptionSettings: vi.fn() }));
vi.mock('$lib/api/transcriptionSettings', () => speakerApi);
const toast = vi.hoisted(() => ({
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}));
vi.mock('$stores/toast', () => ({ toastStore: toast }));
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyWithVarsLocale());

import ASRSettings from './AsrTabsTestHost.svelte';

const PROVIDERS = [
  {
    id: 'deepgram',
    provider: 'deepgram',
    display_name: 'Deepgram',
    supports_diarization: true,
    timestamp_granularity: 'word',
    status: 'tested',
    models: [{ id: 'nova-3', display_name: 'nova-3' }],
  },
];
const config = (uuid: string, isActive = true) => ({
  id: 1,
  uuid,
  user_id: 1,
  name: `cfg-${uuid}`,
  provider: 'deepgram',
  model_name: 'nova-3',
  is_active: isActive,
  has_api_key: true,
  is_shared: false,
  created_at: '',
  updated_at: '',
});

beforeEach(() => {
  vi.clearAllMocks();
  asrApi.getProviders.mockResolvedValue({ providers: PROVIDERS });
  asrApi.getSettings.mockResolvedValue({
    configurations: [config('a'), config('off', false)],
    shared_configurations: [],
    active_configuration_id: null,
    total: 2,
  });
  asrApi.getActiveLocalModel.mockResolvedValue({
    active_model: 'large-v3-turbo',
    source: 'environment',
    available_models: [],
    model_info: {
      display_name: 'Large v3 Turbo',
      description: 'd',
      supports_diarization: true,
      supports_translation: false,
      language_support: 'multilingual',
    },
  });
  asrApi.getStatus.mockResolvedValue({ deployment_mode: 'full' });
  asrApi.setActive.mockResolvedValue({ diarizer_source_reverted: false, pipeline_issues: [] });
  asrApi.clearActive.mockResolvedValue({ diarizer_source_reverted: false, pipeline_issues: [] });
  speakerApi.getTranscriptionSettings.mockResolvedValue(null);
});

async function renderLoaded() {
  const result = render(ASRSettings, { props: { isAdmin: false } });
  const select = await waitFor(() => {
    const el = result.container.querySelector<HTMLSelectElement>('#asr-in-use-select');
    expect(el).not.toBeNull();
    return el as HTMLSelectElement;
  });
  return { ...result, select };
}
const activeBadgeOn = (c: HTMLElement, uuid: string) =>
  Array.from(c.querySelectorAll('.config-card'))
    .find((el) => el.querySelector('.config-name')?.textContent?.trim() === `cfg-${uuid}`)
    ?.querySelector('.active-badge') ?? null;

describe('"Transcribe with" select (Model tab)', () => {
  it('starts on this server model and offers each saved config, a turned-off one disabled', async () => {
    const { select } = await renderLoaded();
    expect(select.value).toBe('');
    const options = Array.from(select.options).map((o) => [o.value, o.disabled]);
    expect(options).toEqual([
      ['', false],
      ['a', false],
      ['off', true],
    ]);
  });

  it('activates a saved config through the API and the Cloud providers list follows', async () => {
    const { container, select } = await renderLoaded();
    await fireEvent.change(select, { target: { value: 'a' } });
    await waitFor(() => expect(asrApi.setActive).toHaveBeenCalledWith('a'));
    await waitFor(() => expect(activeBadgeOn(container, 'a')).not.toBeNull());
    expect(toast.success).toHaveBeenCalledWith('settings.asrProvider.setActive — cfg-a');
  });

  it('goes back to this server model with clear-active', async () => {
    asrApi.getSettings.mockResolvedValue({
      configurations: [config('a')],
      shared_configurations: [],
      active_configuration_id: 'a',
      total: 1,
    });
    const { select } = await renderLoaded();
    expect(select.value).toBe('a');
    await fireEvent.change(select, { target: { value: '' } });
    await waitFor(() => expect(asrApi.clearActive).toHaveBeenCalledTimes(1));
  });

  it('puts the select back and names the reason when the server refuses', async () => {
    asrApi.setActive.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: { code: 'asr_provider_not_allowed', message: 'raw server sentence' } },
      },
    });
    const { select } = await renderLoaded();
    await fireEvent.change(select, { target: { value: 'a' } });
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(toast.error.mock.calls[0][0]).not.toContain('raw server sentence');
    expect(select.value).toBe('');
  });

  it('loads the ASR settings once for both panels', async () => {
    await renderLoaded();
    expect(asrApi.getSettings).toHaveBeenCalledTimes(1);
    expect(asrApi.getProviders).toHaveBeenCalledTimes(1);
  });
});
