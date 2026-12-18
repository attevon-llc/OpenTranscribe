import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
const pipelineApi = vi.hoisted(() => ({ getPipelineView: vi.fn() }));
vi.mock('$lib/api/pipeline', () => pipelineApi);
const asrApi = vi.hoisted(() => ({
  getSettings: vi.fn(),
  getProviders: vi.fn(),
  getProviderDisplayName: (p: string) => p,
}));
vi.mock('$lib/api/asrSettings', () => ({ ASRSettingsApi: asrApi }));

const api = vi.hoisted(() => ({
  getTranscriptionSettings: vi.fn(),
  getTranscriptionSystemDefaults: vi.fn(),
  updateTranscriptionSettings: vi.fn(),
  resetTranscriptionSettings: vi.fn(),
}));
vi.mock('$lib/api/transcriptionSettings', async (importOriginal) => {
  const actual = await importOriginal<typeof import('$lib/api/transcriptionSettings')>();
  return { ...actual, ...api };
});

vi.mock('$lib/api/pyannoteCredential', () => ({
  getPyannoteCredential: vi.fn().mockResolvedValue({
    configured: false,
    locked: false,
    test_status: null,
    test_message: null,
    last_tested: null,
    updated_at: null,
  }),
  savePyannoteCredential: vi.fn(),
  deletePyannoteCredential: vi.fn(),
  testPyannoteCredential: vi.fn(),
}));

import SpeakerDetectionSettings from './SpeakerDetectionSettings.svelte';
import { fullLocalView } from '$lib/settings/pipelineViewFixtures';
import { resetCapabilities } from '$stores/app/capabilities';

const SETTINGS = {
  garbage_cleanup_enabled: true,
  garbage_cleanup_threshold: 50,
  source_language: 'auto',
  translate_to_english: false,
  llm_output_language: 'en',
  vad_threshold: 0.5,
  vad_min_silence_ms: 2000,
  vad_min_speech_ms: 250,
  vad_speech_pad_ms: 400,
  hallucination_silence_threshold: null,
  repetition_penalty: 1.0,
  diarization_source: 'provider',
};

beforeEach(() => {
  vi.clearAllMocks();
  pipelineApi.getPipelineView.mockResolvedValue(fullLocalView());
  asrApi.getSettings.mockResolvedValue({
    configurations: [],
    shared_configurations: [],
    active_configuration_uuid: undefined,
    total: 0,
  });
  asrApi.getProviders.mockResolvedValue({ providers: [] });
  api.getTranscriptionSettings.mockResolvedValue({ ...SETTINGS });
  api.getTranscriptionSystemDefaults.mockResolvedValue({
    garbage_cleanup_threshold: 50,
    diarization_source_default: 'provider',
    available_source_languages: { auto: 'Auto-detect', en: 'English' },
    available_llm_output_languages: { en: 'English', de: 'German' },
    common_languages: ['auto', 'en'],
  });
  api.updateTranscriptionSettings.mockImplementation(async (u) => ({ ...SETTINGS, ...u }));
});

afterEach(() => resetCapabilities());

async function renderLoaded() {
  const result = render(SpeakerDetectionSettings);
  await waitFor(() => expect(result.container.querySelector('#diarization-source')).not.toBeNull());
  return result;
}

async function changeSource(container: HTMLElement, value: string) {
  const select = container.querySelector('#diarization-source') as HTMLSelectElement;
  await fireEvent.change(select, { target: { value } });
}

async function clickSave(container: HTMLElement) {
  await fireEvent.click(
    container.querySelector('[data-testid="form-actions-save"]') as HTMLButtonElement
  );
  await waitFor(() => expect(api.updateTranscriptionSettings).toHaveBeenCalledOnce());
  return api.updateTranscriptionSettings.mock.calls[0][0] as Record<string, unknown>;
}

describe('SpeakerDetectionSettings', () => {
  it('saves only the detection source: no speaker count, range or prompt behaviour', async () => {
    const { container } = await renderLoaded();
    await changeSource(container, 'local');
    const payload = await clickSave(container);
    expect(Object.keys(payload)).toEqual(['diarization_source']);
    expect(payload.diarization_source).toBe('local');
  });

  it('renders no speaker-count controls', async () => {
    const { container } = await renderLoaded();
    for (const id of ['#speaker-behavior', '#min-speakers', '#max-speakers', '#num-speakers']) {
      expect(container.querySelector(id)).toBeNull();
    }
    expect(container.querySelectorAll('input[type="number"]')).toHaveLength(0);
  });

  it('resets only the speakers group and re-applies its defaults', async () => {
    api.resetTranscriptionSettings.mockResolvedValue({
      message: 'ok',
      default_settings: { ...SETTINGS, diarization_source: 'provider' },
    });
    api.getTranscriptionSettings.mockResolvedValue({ ...SETTINGS, diarization_source: 'local' });
    const { container } = await renderLoaded();
    await fireEvent.click(
      container.querySelector('[data-testid="form-actions-reset"]') as HTMLButtonElement
    );
    await waitFor(() => expect(api.resetTranscriptionSettings).toHaveBeenCalledWith('speakers'));
    await waitFor(() =>
      expect((container.querySelector('#diarization-source') as HTMLSelectElement).value).toBe(
        'provider'
      )
    );
  });

  it('keeps the detection source after a reset whose response omits it', async () => {
    const { diarization_source: _omitted, ...withoutSource } = SETTINGS;
    api.resetTranscriptionSettings.mockResolvedValue({
      message: 'ok',
      default_settings: withoutSource,
    });
    api.getTranscriptionSettings.mockResolvedValue({ ...SETTINGS, diarization_source: 'off' });
    const { container } = await renderLoaded();
    await fireEvent.click(
      container.querySelector('[data-testid="form-actions-reset"]') as HTMLButtonElement
    );
    await waitFor(() =>
      expect((container.querySelector('#diarization-source') as HTMLSelectElement).value).toBe(
        'provider'
      )
    );
  });
});
