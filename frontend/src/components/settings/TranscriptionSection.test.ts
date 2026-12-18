import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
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
      available_models: [],
      model_info: null,
    }),
    getStatus: vi.fn().mockResolvedValue(null),
    getProviderDisplayName: (p: string) => p,
  },
  CustomVocabularyApi: { getVocabulary: vi.fn().mockResolvedValue([]) },
}));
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

const catalog = vi.hoisted(() => ({ getLocalModelCatalog: vi.fn() }));
vi.mock('$lib/api/localModels', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/localModels')>()),
  ...catalog,
}));

import { ASRSettingsApi } from '$lib/api/asrSettings';
import TranscriptionSection from './TranscriptionSection.svelte';
import { settingsModalStore } from '$stores/settings/settingsModalStore';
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
  resetCapabilities();
  settingsModalStore.reset();
  api.getTranscriptionSettings.mockResolvedValue({ ...SETTINGS });
  api.getTranscriptionSystemDefaults.mockResolvedValue({
    garbage_cleanup_threshold: 50,
    diarization_source_default: 'provider',
    available_source_languages: { auto: 'Auto-detect', en: 'English' },
    available_llm_output_languages: { en: 'English', de: 'German' },
    common_languages: ['auto', 'en'],
  });
});

const tab = (c: HTMLElement, id: string) => c.querySelector(`#tab-${id}`) as HTMLElement | null;
const panel = (c: HTMLElement, id: string) => c.querySelector(`#tabpanel-${id}`) as HTMLElement;

describe('TranscriptionSection', () => {
  it('renders the plain-user tabs in order, language first and selected', () => {
    const { container } = render(TranscriptionSection);
    const ids = Array.from(container.querySelectorAll('[role="tab"]')).map((el) => el.id);
    expect(ids).toEqual([
      'tab-tx-language',
      'tab-tx-model',
      'tab-tx-cloud',
      'tab-tx-vocabulary',
      'tab-tx-accuracy',
    ]);
    expect(tab(container, 'tx-language')?.getAttribute('aria-selected')).toBe('true');
    expect(container.querySelector('[role="tablist"]')?.getAttribute('aria-label')).toBe(
      'settings.transcription.tabs.ariaLabel'
    );
  });

  it('shows an admin the library and policy tabs locked, naming the tier', async () => {
    const { container } = render(TranscriptionSection, { props: { isAdmin: true } });
    await waitFor(() => expect(tab(container, 'tx-library')).not.toBeNull());
    for (const id of ['tx-library', 'tx-policy']) {
      const locked = tab(container, id) as HTMLButtonElement;
      expect(locked.disabled).toBe(true);
      expect(locked.getAttribute('title')).toBe('settings.nav.requiresSuperAdmin');
      expect(panel(container, id)).toBeNull();
    }
  });

  it('mounts a panel on first visit and keeps it mounted, hidden, after switching away', async () => {
    const { container } = render(TranscriptionSection);
    expect(
      panel(container, 'tx-accuracy').querySelector('.transcription-accuracy-settings')
    ).toBeNull();

    await fireEvent.click(tab(container, 'tx-accuracy') as HTMLElement);
    await waitFor(() =>
      expect(
        panel(container, 'tx-accuracy').querySelector('.transcription-accuracy-settings')
      ).not.toBeNull()
    );
    await fireEvent.click(tab(container, 'tx-language') as HTMLElement);

    expect(panel(container, 'tx-accuracy').hidden).toBe(true);
    expect(
      panel(container, 'tx-accuracy').querySelector('.transcription-accuracy-settings')
    ).not.toBeNull();
    expect(panel(container, 'tx-language').hidden).toBe(false);
  });

  it('pins its tab strip while the panel scrolls beneath it', () => {
    const { container } = render(TranscriptionSection);
    expect(container.querySelector('[role="tablist"]')).toHaveClass('sticky');
  });

  it('opens the requested tab', () => {
    const { container } = render(TranscriptionSection, { props: { initialTab: 'tx-vocabulary' } });
    expect(tab(container, 'tx-vocabulary')?.getAttribute('aria-selected')).toBe('true');
  });

  it('drops the model tab when both ASR capabilities are off and falls back from it', () => {
    const { container } = render(TranscriptionSection, {
      props: { asrCap: false, modelSelectionCap: false, initialTab: 'tx-model' },
    });
    expect(tab(container, 'tx-model')).toBeNull();
    expect(tab(container, 'tx-language')?.getAttribute('aria-selected')).toBe('true');
  });

  it('badges the tab with unsaved edits and flags the whole section dirty', async () => {
    const { container } = render(TranscriptionSection);
    await waitFor(() => expect(container.querySelector('#source-language')).not.toBeNull());
    expect(get(settingsModalStore).dirtyState.transcription).toBeFalsy();

    await fireEvent.change(container.querySelector('#source-language') as HTMLSelectElement, {
      target: { value: 'en' },
    });

    await waitFor(() => expect(get(settingsModalStore).dirtyState.transcription).toBe(true));
    expect(
      tab(container, 'tx-language')?.querySelector('.tab-marker')?.getAttribute('data-marker')
    ).toBe('dot');
    expect(tab(container, 'tx-accuracy')?.querySelector('.tab-badge')).toBeNull();
  });

  it('keeps the edit when the user switches to another tab and back', async () => {
    const { container } = render(TranscriptionSection);
    await waitFor(() => expect(container.querySelector('#source-language')).not.toBeNull());
    await fireEvent.change(container.querySelector('#source-language') as HTMLSelectElement, {
      target: { value: 'en' },
    });
    await fireEvent.click(tab(container, 'tx-vocabulary') as HTMLElement);
    await fireEvent.click(tab(container, 'tx-language') as HTMLElement);

    expect((container.querySelector('#source-language') as HTMLSelectElement).value).toBe('en');
  });

  it('mounts no locked panel and requests nothing for a plain admin, even on a deep link', async () => {
    const policy = await import('$lib/api/asrProviderPolicy');
    const policySpy = vi.spyOn(policy, 'getProviderPolicy');
    for (const initialTab of ['tx-library', 'tx-policy'] as const) {
      const { container, unmount } = render(TranscriptionSection, {
        props: { isAdmin: true, isSuperAdmin: false, initialTab },
      });
      await waitFor(() => expect(ASRSettingsApi.getProviders).toHaveBeenCalled());
      await waitFor(() => expect(tab(container, 'tx-library')).not.toBeNull());
      expect((tab(container, 'tx-library') as HTMLButtonElement).disabled).toBe(true);
      expect(container.querySelector('[data-testid="local-model-library"]')).toBeNull();
      expect(container.querySelector('[data-testid="asr-policy"]')).toBeNull();
      expect(tab(container, 'tx-language')?.getAttribute('aria-selected')).toBe('true');
      unmount();
    }
    expect(catalog.getLocalModelCatalog).not.toHaveBeenCalled();
    expect(policySpy).not.toHaveBeenCalled();
  });

  it('never shows a super admin the model library on a lite deployment, even via deep link', async () => {
    vi.mocked(ASRSettingsApi.getStatus).mockResolvedValue({ deployment_mode: 'lite' } as never);
    const { container } = render(TranscriptionSection, {
      props: { isAdmin: true, isSuperAdmin: true, initialTab: 'tx-library' },
    });
    await waitFor(() => expect(ASRSettingsApi.getStatus).toHaveBeenCalled());
    await waitFor(() => expect(tab(container, 'tx-model')).not.toBeNull());
    expect(tab(container, 'tx-library')).toBeNull();
    expect(panel(container, 'tx-library')).toBeNull();
    expect(catalog.getLocalModelCatalog).not.toHaveBeenCalled();
  });

  it('shows the model library once a full deployment is known', async () => {
    vi.mocked(ASRSettingsApi.getStatus).mockResolvedValue({ deployment_mode: 'full' } as never);
    const { container } = render(TranscriptionSection, {
      props: { isAdmin: true, isSuperAdmin: true },
    });
    await waitFor(() => expect(tab(container, 'tx-library')).not.toBeNull());
    expect((tab(container, 'tx-library') as HTMLButtonElement).disabled).toBe(false);
  });
});
