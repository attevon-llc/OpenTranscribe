import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/svelte';

const api = vi.hoisted(() => ({
  getTranscriptionSettings: vi.fn(),
  updateTranscriptionSettings: vi.fn(),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn() }));

vi.mock('$lib/api/transcriptionSettings', () => api);
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));
vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: null })
);

import AsrEngineSettings from './AsrEngineSettings.svelte';

const settings = (over: Record<string, unknown> = {}) => ({
  asr_family: 'auto',
  engine_backend_active: true,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  api.getTranscriptionSettings.mockResolvedValue(settings());
});

const radio = (name: RegExp) => screen.getByRole('radio', { name });

describe('AsrEngineSettings', () => {
  it('offers the three options with the saved one selected', async () => {
    api.getTranscriptionSettings.mockResolvedValue(settings({ asr_family: 'whisper' }));
    render(AsrEngineSettings);
    await waitFor(() => expect(radio(/^Whisper/)).toBeChecked());
    expect(screen.getAllByRole('radio')).toHaveLength(3);
    expect(radio(/^Auto \(speed\)/)).not.toBeChecked();
    expect(screen.getByText(/25 European languages/)).toBeInTheDocument();
  });

  it('saves the choice on change', async () => {
    api.updateTranscriptionSettings.mockResolvedValue(settings({ asr_family: 'parakeet' }));
    render(AsrEngineSettings);
    await waitFor(() => expect(radio(/^Parakeet/)).toBeEnabled());
    await fireEvent.click(radio(/^Parakeet/));
    await waitFor(() =>
      expect(api.updateTranscriptionSettings).toHaveBeenCalledWith({ asr_family: 'parakeet' })
    );
    await waitFor(() => expect(radio(/^Parakeet/)).toBeChecked());
  });

  it('is disabled and says why when the engine backend is not active', async () => {
    api.getTranscriptionSettings.mockResolvedValue(settings({ engine_backend_active: false }));
    render(AsrEngineSettings);
    await waitFor(() => expect(screen.getByTestId('asr-engine-inactive')).toBeInTheDocument());
    for (const input of screen.getAllByRole('radio')) expect(input).toBeDisabled();
  });

  it('puts the previous choice back and tells the user when the save fails', async () => {
    api.updateTranscriptionSettings.mockRejectedValue(new Error('down'));
    render(AsrEngineSettings);
    await waitFor(() => expect(radio(/^Whisper/)).toBeEnabled());
    await fireEvent.click(radio(/^Whisper/));
    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(radio(/^Auto \(speed\)/)).toBeChecked();
  });
});
