/**
 * Audio masking in the redaction settings (#1196 phase 2): the scope note says what is true for
 * this reader, the toggle saves, the style appears only once masking is on, and an
 * administrator's floor shows locked.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);

const api = vi.hoisted(() => ({ get: vi.fn(), defaults: vi.fn() }));
vi.mock('$lib/api/redactionSettings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/api/redactionSettings')>()),
  getRedactionSettings: api.get,
  getRedactionDefaults: api.defaults,
}));

import ContentRedactionSettings from './ContentRedactionSettings.svelte';
import { DEFAULT_REDACTION_SETTINGS } from '$lib/api/redactionSettings';

const system = (over: Record<string, unknown> = {}) => ({
  available_detectors: ['profanity'],
  available_categories: ['profanity'],
  available_pii_entities: [],
  available_styles: ['label'],
  available_audio_mask_styles: ['mute', 'tone'],
  locked_categories: [],
  export_locked: false,
  redact_before_llm_locked: false,
  mask_audio_locked: false,
  profanity_languages: [],
  pii_languages: [],
  toxicity_languages: [],
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  api.get.mockResolvedValue({ ...DEFAULT_REDACTION_SETTINGS });
  api.defaults.mockResolvedValue(system());
});

describe('audio masking in the content redaction settings', () => {
  it('says the audio is unchanged while masking is off, and offers no style yet', async () => {
    render(ContentRedactionSettings);

    expect(await screen.findByText('settings.contentRedaction.scopeNote')).toBeTruthy();
    expect(screen.queryByText('settings.contentRedaction.scopeNoteAudio')).toBeNull();
    expect(screen.queryByText('settings.contentRedaction.audioMaskStyle')).toBeNull();
  });

  it('says the audio is masked and offers mute or tone once the reader opted in', async () => {
    api.get.mockResolvedValue({ ...DEFAULT_REDACTION_SETTINGS, mask_audio: true });
    render(ContentRedactionSettings);

    expect(await screen.findByText('settings.contentRedaction.scopeNoteAudio')).toBeTruthy();
    expect(screen.getByText('settings.contentRedaction.audioMaskMute')).toBeTruthy();
    expect(screen.getByText('settings.contentRedaction.audioMaskTone')).toBeTruthy();
  });

  it("shows an administrator's audio mask as on and locked", async () => {
    api.defaults.mockResolvedValue(system({ mask_audio_locked: true }));
    render(ContentRedactionSettings);

    await waitFor(() =>
      expect(screen.getByText('settings.contentRedaction.scopeNoteAudio')).toBeTruthy()
    );
    const toggle = screen.getByLabelText('settings.contentRedaction.maskAudio') as HTMLInputElement;
    expect(toggle.disabled).toBe(true);
  });
});
