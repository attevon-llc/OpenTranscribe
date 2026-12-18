import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$lib/axios', async () => (await import('$testMocks/serviceMocks')).axiosInstanceMock());

vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);

vi.mock('$stores/app/locale', () => ({
  t: {
    subscribe: (
      run: (value: (key: string, params?: Record<string, unknown>) => string) => void
    ) => (run((k, params) => (params ? `${k}:${JSON.stringify(params)}` : k)), () => {}),
  },
}));

import axiosInstance from '$lib/axios';
import { toastStore } from '$stores/app/toast';
import EngineSettings from './EngineSettings.svelte';

const get = vi.mocked(axiosInstance.get);
const del = vi.mocked(axiosInstance.delete);

function makeSettings() {
  return {
    boundary_smoothing_enabled: { value: true, source: 'default' },
    boundary_acoustic_recheck_enabled: { value: false, source: 'default' },
    boundary_acoustic_cosine_margin: { value: 0.05, source: 'default' },
    boundary_acoustic_max_word_dur: { value: 1.0, source: 'default' },
    engine_families: { value: ['external', 'parakeet', 'whisper'], source: 'db' },
  };
}

describe('EngineSettings - dirty state, translated options, headings', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    get.mockResolvedValue({ data: makeSettings() });
  });

  it('dispatches change with hasChanges true after an edit, false when reverted', async () => {
    const changes: boolean[] = [];
    render(EngineSettings, {
      events: {
        change: (e: CustomEvent<{ hasChanges: boolean }>) => changes.push(e.detail.hasChanges),
      },
    } as never);

    const whisper = await screen.findByLabelText<HTMLInputElement>(
      'settings.engineSettings.familyWhisper'
    );
    await fireEvent.click(whisper);
    await waitFor(() => expect(changes.at(-1)).toBe(true));

    await fireEvent.click(whisper);
    await waitFor(() => expect(changes.at(-1)).toBe(false));
  });

  it('offers one switch per engine family, all on by default', async () => {
    render(EngineSettings);
    await screen.findByLabelText('settings.engineSettings.familyWhisper');
    for (const key of [
      'settings.engineSettings.familyParakeet',
      'settings.engineSettings.familyWhisper',
      'settings.engineSettings.familyExternal',
    ]) {
      expect(screen.getByLabelText<HTMLInputElement>(key).checked).toBe(true);
    }
  });

  it('shows no removed diarizer backend or sidecar controls', async () => {
    const { container } = render(EngineSettings);
    await screen.findByLabelText('settings.engineSettings.familyWhisper');
    expect(container.querySelector('#diarizer-backend')).toBeNull();
    expect(container.querySelector('#diarizer-require-sidecar-input')).toBeNull();
    expect(container.querySelector('[data-testid="sidecar-status"]')).toBeNull();
  });

  it('renders the two group headings', async () => {
    const { container } = render(EngineSettings);
    await screen.findByLabelText('settings.engineSettings.familyWhisper');
    const headings = Array.from(container.querySelectorAll('.group-title')).map(
      (h) => h.textContent?.trim()
    );
    expect(headings).toEqual([
      'settings.engineSettings.familiesHeading',
      'settings.engineSettings.boundaryHeading',
    ]);
  });

  it('keeps the re-check thresholds behind Advanced, and disabled while the re-check is off', async () => {
    render(EngineSettings);
    await screen.findByLabelText('settings.engineSettings.familyWhisper');
    expect(
      screen.queryByLabelText('settings.engineSettings.boundaryAcousticCosineMargin')
    ).toBeNull();
    await fireEvent.click(
      screen.getByRole('button', { name: 'settings.engineSettings.advancedToggle' })
    );
    const margin = await screen.findByLabelText<HTMLInputElement>(
      'settings.engineSettings.boundaryAcousticCosineMargin'
    );
    expect(margin).toBeDisabled();
    expect(
      screen.getByLabelText<HTMLInputElement>('settings.engineSettings.boundaryAcousticMaxWordDur')
    ).toBeDisabled();
  });

  it('translates the reset failure fallback', async () => {
    del.mockRejectedValue({});
    render(EngineSettings);
    await screen.findByLabelText('settings.engineSettings.familyWhisper');
    await fireEvent.click(
      screen.getAllByRole('button', { name: 'settings.engineSettings.resetKey' })[0]
    );
    await waitFor(() => expect(toastStore.error).toHaveBeenCalled());
    expect(vi.mocked(toastStore.error).mock.calls[0][0]).toBe(
      'settings.engineSettings.resetFailed:{"key":"engine_families"}'
    );
  });
});
