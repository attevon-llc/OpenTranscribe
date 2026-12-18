/**
 * The recording form keeps its values and changed flag in a per-modal store, loads from and saves to
 * the settings API through `recordingSettings.ts`, and mirrors its dirty state into the modal store.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { get } from 'svelte/store';

const api = vi.hoisted(() => ({
  loadRecording: vi.fn(),
  saveRecording: vi.fn(),
  resetRecording: vi.fn(),
}));
vi.mock('$lib/settings/recordingSettings', () => api);
vi.mock('$stores/locale');

import { createRecordingForm } from './recordingForm';
import { settingsModalStore } from '$stores/settingsModalStore';

const LOADED = {
  max_recording_duration: 60,
  recording_quality: 'maximum',
  auto_stop_enabled: false,
};

beforeEach(() => {
  vi.clearAllMocks();
  settingsModalStore.clearAllDirty();
});

describe('createRecordingForm', () => {
  it('starts with the defaults and nothing changed', () => {
    const form = createRecordingForm();
    expect(get(form)).toEqual({
      maxDuration: 120,
      quality: 'high',
      autoStop: true,
      changed: false,
      loading: false,
    });
  });

  it('fills the fields from the saved settings and clears the changed flag', async () => {
    api.loadRecording.mockResolvedValue(LOADED);
    const form = createRecordingForm();
    form.markChanged();
    await form.load();
    expect(get(form)).toMatchObject({ maxDuration: 60, quality: 'maximum', autoStop: false });
    expect(get(form).changed).toBe(false);
    expect(get(form).loading).toBe(false);
  });

  it('keeps the entered values when the load fails', async () => {
    api.loadRecording.mockResolvedValue(null);
    const form = createRecordingForm();
    form.update((s) => ({ ...s, maxDuration: 30 }));
    await form.load();
    expect(get(form).maxDuration).toBe(30);
  });

  it('marks the form and the modal dirty on a change', () => {
    const form = createRecordingForm();
    form.markChanged();
    expect(get(form).changed).toBe(true);
    expect(settingsModalStore.hasAnyDirty(get(settingsModalStore))).toBe(true);
  });

  it('saves the entered values, then clears the changed flag and the modal dirty state', async () => {
    api.saveRecording.mockResolvedValue(true);
    const form = createRecordingForm();
    form.update((s) => ({ ...s, maxDuration: 45, quality: 'standard', autoStop: false }));
    form.markChanged();
    await form.save();
    expect(api.saveRecording).toHaveBeenCalledWith(
      { max_recording_duration: 45, recording_quality: 'standard', auto_stop_enabled: false },
      expect.any(Function)
    );
    expect(get(form).changed).toBe(false);
    expect(settingsModalStore.hasAnyDirty(get(settingsModalStore))).toBe(false);
  });

  it('stays changed when the save is refused', async () => {
    api.saveRecording.mockResolvedValue(false);
    const form = createRecordingForm();
    form.markChanged();
    await form.save();
    expect(get(form).changed).toBe(true);
    expect(get(form).loading).toBe(false);
  });

  it('reloads the defaults on reset and clears the dirty state', async () => {
    api.resetRecording.mockImplementation(async (_t: unknown, reload: () => Promise<void>) => {
      await reload();
      return true;
    });
    api.loadRecording.mockResolvedValue(LOADED);
    const form = createRecordingForm();
    form.markChanged();
    await form.reset();
    expect(get(form)).toMatchObject({ maxDuration: 60, changed: false });
    expect(settingsModalStore.hasAnyDirty(get(settingsModalStore))).toBe(false);
  });
});
