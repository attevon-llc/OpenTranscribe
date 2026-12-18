import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/transcriptionSettingsFixtures'));
vi.mock('$stores/locale');
vi.mock('$stores/toast');
vi.mock('$lib/api/pipeline', () => mocks.pipelineApi);
vi.mock('$lib/api/asrSettings', () => mocks.asrSettingsModule());

vi.mock('$lib/api/transcriptionSettings', () => mocks.transcriptionSettingsModule());

vi.mock('$lib/api/pyannoteCredential', () => mocks.pyannoteCredentialModule(false));

import SpeakerDetectionSettings from './SpeakerDetectionSettings.svelte';
import {
  api,
  SETTINGS,
  stubSpeakerDetectionProviders,
  stubTranscriptionSettings,
} from '$testMocks/transcriptionSettingsFixtures';
import { lockCapabilities } from '$testMocks/capabilityLocks';
import { fullLocalView } from '$lib/settings/pipelineViewFixtures';
import { resetCapabilities } from '$stores/capabilities';

beforeEach(() => {
  vi.clearAllMocks();
  stubSpeakerDetectionProviders(fullLocalView());
  stubTranscriptionSettings();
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
  return api.updateTranscriptionSettings.mock.lastCall?.[0] as Record<string, unknown>;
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

/**
 * `transcription.diarization_source` is deployment-owned: the control is hidden and the
 * value is left out of the save payload so the request never tries to change it.
 */
async function saveAfterSourceChange(container: HTMLElement) {
  await changeSource(container, 'off');
  return clickSave(container);
}

describe('SpeakerDetectionSettings deployment lock', () => {
  it('shows the detection source by default and saves it', async () => {
    const { container } = await renderLoaded();
    expect(container.querySelector('#diarization-source')).not.toBeNull();
    expect(await saveAfterSourceChange(container)).toHaveProperty('diarization_source');
  });

  it('shows the detection source read-only, says why, and has nothing to save when locked', async () => {
    lockCapabilities({ 'transcription.diarization_source': false });
    const { container } = await renderLoaded();
    const select = container.querySelector('#diarization-source') as HTMLSelectElement;
    expect(select.disabled).toBe(true);
    expect(container.querySelector('[data-testid="source-locked-note"]')).not.toBeNull();
    expect(
      (container.querySelector('[data-testid="form-actions-save"]') as HTMLButtonElement).disabled
    ).toBe(true);
    expect(api.updateTranscriptionSettings).not.toHaveBeenCalled();
  });
});
