import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, fireEvent, waitFor } from '@testing-library/svelte';

const mocks = await vi.hoisted(() => import('$testMocks/transcriptionSettingsFixtures'));
vi.mock('$stores/locale');
vi.mock('$stores/toast');
vi.mock('$lib/api/asrSettings', () => mocks.asrStatusModule());

vi.mock('$lib/api/transcriptionSettings', () => mocks.transcriptionSettingsModule());

import TranscriptionAccuracySettings from './TranscriptionAccuracySettings.svelte';
import { api, SETTINGS, stubTranscriptionSettings } from '$testMocks/transcriptionSettingsFixtures';
import { lockCapabilities } from '$testMocks/capabilityLocks';
import { resetCapabilities } from '$stores/capabilities';

beforeEach(() => {
  vi.clearAllMocks();
  stubTranscriptionSettings();
});

afterEach(() => resetCapabilities());

async function renderLoaded() {
  const result = render(TranscriptionAccuracySettings);
  await waitFor(() => expect(result.container.querySelector('.btn-primary')).not.toBeNull());
  return result;
}

describe('TranscriptionAccuracySettings', () => {
  it('renders the VAD and accuracy cards open, with no collapsible', async () => {
    const { container } = await renderLoaded();
    for (const id of [
      '#vad-threshold',
      '#vad-min-silence',
      '#vad-min-speech',
      '#vad-speech-pad',
      '#hallucination-toggle',
      '#repetition-penalty',
    ]) {
      expect(container.querySelector(id), id).not.toBeNull();
    }
    expect(container.querySelector('.collapsible-header')).toBeNull();
  });

  it('shows each system default inside the card holding the control it describes', async () => {
    const { container } = await renderLoaded();
    const cardOf = (id: string) => container.querySelector(id)!.closest('.settings-section')!;
    const vad = cardOf('#vad-threshold');
    const repetition = cardOf('#repetition-penalty');

    expect(cardOf('#vad-speech-pad')).toBe(vad);
    expect(vad.textContent).toContain('settings.transcription.vadDefaultsValue');
    expect(vad.textContent).not.toContain('settings.transcription.repetitionDefaultsValue');
    expect(repetition).not.toBe(vad);
    expect(repetition.textContent).toContain('settings.transcription.repetitionDefaultsValue');
    expect(repetition.textContent).not.toContain('settings.transcription.vadDefaultsValue');
  });

  it('saves only cleanup, VAD, hallucination and repetition fields', async () => {
    const { container } = await renderLoaded();
    await fireEvent.input(container.querySelector('#vad-min-silence') as HTMLInputElement, {
      target: { value: '1500' },
    });
    await fireEvent.click(container.querySelector('.btn-primary') as HTMLButtonElement);
    await waitFor(() => expect(api.updateTranscriptionSettings).toHaveBeenCalledOnce());
    const payload = api.updateTranscriptionSettings.mock.lastCall?.[0] as Record<string, unknown>;
    expect(Object.keys(payload).sort()).toEqual([
      'garbage_cleanup_enabled',
      'garbage_cleanup_threshold',
      'hallucination_silence_threshold',
      'repetition_penalty',
      'vad_min_silence_ms',
      'vad_min_speech_ms',
      'vad_speech_pad_ms',
      'vad_threshold',
    ]);
    expect(payload.vad_min_silence_ms).toBe(1500);
    expect(payload.hallucination_silence_threshold).toBeNull();
  });

  it('resets only the accuracy group', async () => {
    api.resetTranscriptionSettings.mockResolvedValue({ message: 'ok', default_settings: SETTINGS });
    const { container } = await renderLoaded();
    await fireEvent.click(container.querySelector('.btn-secondary') as HTMLButtonElement);
    await waitFor(() => expect(api.resetTranscriptionSettings).toHaveBeenCalledWith('accuracy'));
  });

  it('blocks saving an out-of-range cleanup threshold', async () => {
    const { container } = await renderLoaded();
    await fireEvent.input(container.querySelector('input[type="number"]') as HTMLInputElement, {
      target: { value: '5' },
    });
    expect(container.querySelector('.validation-error')?.textContent).toContain(
      'settings.transcription.validationThresholdRange'
    );
    expect((container.querySelector('.btn-primary') as HTMLButtonElement).disabled).toBe(true);
  });
});

/**
 * `transcription.advanced` is deployment-owned: the VAD and accuracy cards are hidden and
 * their fields are left out of the save payload. Noise cleanup stays editable.
 */
async function saveAfterCleanupChange(container: HTMLElement) {
  await fireEvent.input(container.querySelector('input[type="number"]') as HTMLInputElement, {
    target: { value: '80' },
  });
  await fireEvent.click(container.querySelector('.btn-primary') as HTMLButtonElement);
  await waitFor(() => expect(api.updateTranscriptionSettings).toHaveBeenCalledOnce());
  return api.updateTranscriptionSettings.mock.lastCall?.[0] as Record<string, unknown>;
}

describe('TranscriptionAccuracySettings deployment lock', () => {
  it('shows the advanced cards by default and saves them', async () => {
    const { container } = await renderLoaded();
    expect(container.querySelector('#vad-threshold')).not.toBeNull();
    expect(await saveAfterCleanupChange(container)).toHaveProperty('vad_threshold');
  });

  it('hides and does not send locked settings', async () => {
    lockCapabilities({ 'transcription.advanced': false });
    const { container } = await renderLoaded();
    expect(container.querySelector('#vad-threshold')).toBeNull();
    expect(container.querySelector('#repetition-penalty')).toBeNull();

    const payload = await saveAfterCleanupChange(container);
    expect(payload.garbage_cleanup_threshold).toBe(80);
    for (const key of [
      'vad_threshold',
      'vad_min_silence_ms',
      'vad_min_speech_ms',
      'vad_speech_pad_ms',
      'hallucination_silence_threshold',
      'repetition_penalty',
    ]) {
      expect(payload).not.toHaveProperty(key);
    }
  });
});
