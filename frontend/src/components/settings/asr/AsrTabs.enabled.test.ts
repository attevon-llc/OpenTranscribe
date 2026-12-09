import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const asrApi = vi.hoisted(() => ({
  getProviders: vi.fn(),
  getSettings: vi.fn(),
  getActiveLocalModel: vi.fn(),
  getStatus: vi.fn(),
  setActive: vi.fn(),
  setEnabled: vi.fn(),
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

import { ASR_PROVIDERS, asrConfig, cardOf } from '$testMocks/asrTabsFixtures';
import AsrTabsHost from './AsrTabsTestHost.svelte';

beforeEach(() => {
  vi.clearAllMocks();
  asrApi.getProviders.mockResolvedValue({ providers: ASR_PROVIDERS });
  asrApi.getSettings.mockResolvedValue({
    configurations: [asrConfig('a'), asrConfig('b', false)],
    shared_configurations: [],
    active_configuration_uuid: 'a',
    active_configuration_id: 'a',
    total: 2,
  });
  asrApi.getActiveLocalModel.mockResolvedValue(null);
  asrApi.getStatus.mockResolvedValue({ deployment_mode: 'full' });
  speakerApi.getTranscriptionSettings.mockResolvedValue({
    diarization_source: 'default',
    diarization_asr_config_uuid: null,
  });
});

async function renderLoaded() {
  const result = render(AsrTabsHost, { props: { isAdmin: false } });
  await waitFor(() => expect(result.container.querySelectorAll('.config-card').length).toBe(2));
  return result;
}
const toggleOf = (c: HTMLElement, uuid: string) =>
  cardOf(c, uuid).querySelector<HTMLInputElement>('[data-testid="asr-enabled-toggle"]')!;

describe('the per-configuration on/off switch', () => {
  it('shows each configuration as on or off', async () => {
    const { container } = await renderLoaded();

    expect(toggleOf(container, 'a').checked).toBe(true);
    expect(toggleOf(container, 'b').checked).toBe(false);
  });

  it('turns a configuration off through the API and drops the active badge', async () => {
    asrApi.setEnabled.mockResolvedValue(asrConfig('a', false));
    const { container } = await renderLoaded();

    await fireEvent.click(toggleOf(container, 'a'));

    await waitFor(() => expect(asrApi.setEnabled).toHaveBeenCalledWith('a', false));
    await waitFor(() =>
      expect(toast.success).toHaveBeenCalledWith('settings.asrProvider.enableOff', 3000)
    );
    expect(cardOf(container, 'a').querySelector('.active-badge')).toBeNull();
  });

  it('turns an off configuration on', async () => {
    asrApi.setEnabled.mockResolvedValue(asrConfig('b', true));
    const { container } = await renderLoaded();

    await fireEvent.click(toggleOf(container, 'b'));

    await waitFor(() => expect(asrApi.setEnabled).toHaveBeenCalledWith('b', true));
    await waitFor(() => expect(toggleOf(container, 'b').checked).toBe(true));
  });

  it('puts the switch back and names the reason when the server refuses', async () => {
    asrApi.setEnabled.mockRejectedValue({
      response: {
        status: 409,
        data: { detail: { code: 'local_asr_unavailable', message: 'raw server sentence' } },
      },
    });
    const { container } = await renderLoaded();

    await fireEvent.click(toggleOf(container, 'a'));

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(toast.error.mock.calls[0][0]).not.toContain('raw server sentence');
    expect(toggleOf(container, 'a').checked).toBe(true);
    expect(cardOf(container, 'a').querySelector('.active-badge')).not.toBeNull();
  });
});

describe('the switch text is part of the control', () => {
  it('clicking the "enabled" text flips the switch', async () => {
    asrApi.setEnabled.mockResolvedValue(asrConfig('a', false));
    const { container } = await renderLoaded();

    const card = cardOf(container, 'a');
    await fireEvent.click(card.querySelector('label[for^="asr-enabled-label-"]')!);

    await waitFor(() => expect(asrApi.setEnabled).toHaveBeenCalledWith('a', false));
    expect(toggleOf(container, 'a').getAttribute('role')).toBe('switch');
  });
});
