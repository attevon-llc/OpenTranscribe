import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const asrApi = vi.hoisted(() => ({
  createConfig: vi.fn(),
  getProviderDisplayName: (p: string) => p,
  formatPricePerHour: () => '',
}));
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: asrApi }));
vi.mock('$stores/toast', () => ({
  toastStore: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));
vi.mock('$stores/locale', async () => (await import('$testMocks/localeMocks')).keyWithVarsLocale());

import ASRConfigModal from './ASRConfigModal.svelte';
import type { ASRProviderInfo } from '$lib/api/asrSettings';

const PROVIDERS = [
  {
    id: 'openai_compatible',
    provider: 'openai_compatible',
    display_name: 'OpenAI-compatible server',
    requires_api_key: false,
    supports_base_url: true,
    supports_diarization: false,
    speaker_count_hints: [],
    timestamp_granularity: 'word',
    status: 'experimental',
    sdk_available: true,
    models: [{ id: 'custom', display_name: 'Custom model' }],
  },
] as unknown as ASRProviderInfo[];

const q = (s: string) => document.querySelector(s) as HTMLInputElement;

async function open() {
  render(ASRConfigModal, { props: { show: true, providers: PROVIDERS } });
  const provider = await waitFor(() => {
    expect(q('#asr-provider')).not.toBeNull();
    return q('#asr-provider');
  });
  await fireEvent.change(provider, { target: { value: 'openai_compatible' } });
  await waitFor(() => expect(q('#asr-model')).not.toBeNull());
}

beforeEach(() => vi.clearAllMocks());

describe('openai_compatible provider in the ASR modal', () => {
  it('uses a free-text model field instead of the custom sentinel select', async () => {
    await open();
    expect(q('#asr-model').tagName).toBe('INPUT');
  });

  it('keeps Save disabled until a base URL is entered, and needs no API key', async () => {
    await open();
    await fireEvent.input(q('#asr-model'), { target: { value: 'whisper-large-v3' } });
    const save = q('.btn-save') as unknown as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await fireEvent.input(q('#asr-baseurl'), { target: { value: 'http://10.0.0.5:8000' } });
    await waitFor(() => expect(save.disabled).toBe(false));
  });

  it('marks the API key optional and shows the audio egress note', async () => {
    await open();
    expect(document.body.textContent).toContain('settings.asrProvider.fields.apiKeyOptional');
    expect(document.body.textContent).toContain('settings.asrProvider.compatibleEgressNote');
  });
});
