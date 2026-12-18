import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/transcriptionSettingsFixtures'));
vi.mock('$stores/locale');
vi.mock('$stores/toast');
vi.mock('$lib/api/asrSettings', () => mocks.asrStatusModule());

vi.mock('$lib/api/transcriptionSettings', () => mocks.transcriptionSettingsModule());

import TranscriptionLanguageSettings from './TranscriptionLanguageSettings.svelte';
import { api, SETTINGS, stubTranscriptionSettings } from '$testMocks/transcriptionSettingsFixtures';
import { resetCapabilities } from '$stores/capabilities';

beforeEach(() => {
  vi.clearAllMocks();
  stubTranscriptionSettings();
});

afterEach(() => resetCapabilities());

async function renderLoaded() {
  const result = render(TranscriptionLanguageSettings);
  await waitFor(() =>
    expect(result.container.querySelector('#llm-output-language')).not.toBeNull()
  );
  return result;
}

describe('TranscriptionLanguageSettings', () => {
  it('saves only the three language fields', async () => {
    const { container } = await renderLoaded();
    await fireEvent.change(container.querySelector('#llm-output-language') as HTMLSelectElement, {
      target: { value: 'de' },
    });
    await fireEvent.click(container.querySelector('.btn-primary') as HTMLButtonElement);
    await waitFor(() => expect(api.updateTranscriptionSettings).toHaveBeenCalledOnce());
    expect(api.updateTranscriptionSettings).toHaveBeenCalledWith({
      source_language: 'auto',
      translate_to_english: false,
      llm_output_language: 'de',
    });
  });

  it('shows the language defaults in the language card and the summary default beside its select', async () => {
    const { container } = await renderLoaded();
    const cardOf = (id: string) => container.querySelector(id)!.closest('.settings-section')!;
    const language = cardOf('#source-language');
    const summary = cardOf('#llm-output-language');

    expect(language).not.toBe(summary);
    expect(language.textContent).toContain('settings.transcription.languageDefaultsValue');
    expect(language.textContent).not.toContain('settings.transcription.aiLanguageDefaultsValue');
    expect(summary.textContent).toContain('settings.transcription.aiLanguageDefaultsValue');
    expect(summary.textContent).not.toContain('settings.transcription.languageDefaultsValue');
  });

  it('resets only the language group and applies its defaults', async () => {
    api.getTranscriptionSettings.mockResolvedValue({ ...SETTINGS, llm_output_language: 'de' });
    api.resetTranscriptionSettings.mockResolvedValue({ message: 'ok', default_settings: SETTINGS });
    const { container } = await renderLoaded();
    await fireEvent.click(container.querySelector('.btn-secondary') as HTMLButtonElement);
    await waitFor(() => expect(api.resetTranscriptionSettings).toHaveBeenCalledWith('language'));
    await waitFor(() =>
      expect((container.querySelector('#llm-output-language') as HTMLSelectElement).value).toBe(
        'en'
      )
    );
  });

  it('keeps the save button disabled until a field changes', async () => {
    const { container } = await renderLoaded();
    const save = container.querySelector('.btn-primary') as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await fireEvent.change(container.querySelector('#source-language') as HTMLSelectElement, {
      target: { value: 'en' },
    });
    expect(save.disabled).toBe(false);
  });

  it('renders the AI-language select in its own card', async () => {
    const { container } = await renderLoaded();
    const card = (container.querySelector('#llm-output-language') as HTMLElement).closest(
      '.settings-section'
    );
    expect(card?.querySelector('#source-language')).toBeNull();
    expect(card?.querySelector('.settings-card-title')?.textContent).toContain(
      'settings.transcription.aiLanguageHeading'
    );
  });
});
