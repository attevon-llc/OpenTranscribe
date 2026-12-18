import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());
vi.mock('$stores/settings/settingsModalStore', () => ({ settingsModalStore: { open: vi.fn() } }));
const listEngines = vi.fn();
vi.mock('$lib/api/live', () => ({
  LiveApi: { listEngines: (...a: unknown[]) => listEngines(...a) },
}));
const startMicPreview = vi.fn();
vi.mock('$lib/live/micPreview', () => ({
  startMicPreview: (...a: unknown[]) => startMicPreview(...a),
}));
const privacy = vi.fn();
vi.mock('$stores/privacy/privacyPolicy', () => ({ loadEffectivePrivacy: () => privacy() }));

import LiveSetupCard from '$components/live/LiveSetupCard.svelte';

const engine = {
  engine: 'parakeet',
  installed: true,
  licence_accepted: true,
  languages: ['en', 'de'],
  latency_class: 'medium',
  capacity_free: 1,
};

function grantMicrophone() {
  const stop = vi.fn();
  startMicPreview.mockResolvedValue({ devices: [], stop });
  return stop;
}

beforeEach(() => {
  listEngines.mockReset().mockResolvedValue([engine]);
  startMicPreview.mockReset();
  privacy.mockReset().mockResolvedValue({ voiceprint_matching: { enabled: true } });
});

describe('LiveSetupCard', () => {
  it('shows the recording notice and keeps Start disabled until the microphone is allowed', async () => {
    render(LiveSetupCard);
    expect(screen.getByTestId('live-recording-notice')).toHaveTextContent(
      /know they are being recorded/i
    );
    expect(screen.getByTestId('live-start')).toHaveAttribute('disabled');
    grantMicrophone();
    await fireEvent.click(screen.getByRole('button', { name: /allow microphone access/i }));
    await waitFor(() => expect(screen.getByTestId('live-start')).not.toHaveAttribute('disabled'));
  });

  it('explains a refused microphone', async () => {
    startMicPreview.mockRejectedValue(new DOMException('no', 'NotAllowedError'));
    render(LiveSetupCard);
    await fireEvent.click(screen.getByRole('button', { name: /allow microphone access/i }));
    expect(await screen.findByTestId('live-mic-denied')).toHaveTextContent(/denied/i);
    expect(screen.getByTestId('live-start')).toHaveAttribute('disabled');
  });

  it('releases the preview and emits the choices on Start', async () => {
    const stop = grantMicrophone();
    const started = vi.fn();
    render(LiveSetupCard, { events: { start: (e: CustomEvent) => started(e.detail) } });
    await fireEvent.click(screen.getByRole('button', { name: /allow microphone access/i }));
    await waitFor(() => expect(screen.getByTestId('live-start')).not.toHaveAttribute('disabled'));
    await fireEvent.input(screen.getByLabelText(/title/i), { target: { value: ' Weekly sync ' } });
    await fireEvent.click(screen.getByTestId('voiceprint-consent'));
    await fireEvent.click(screen.getByTestId('live-start'));

    expect(stop).toHaveBeenCalledTimes(1);
    expect(started).toHaveBeenCalledWith(
      expect.objectContaining({
        language: 'auto',
        engine: 'auto',
        title: 'Weekly sync',
        voiceprintConsent: 'granted',
      })
    );
  });

  it('records the statement as declined when the box stays unchecked, and unset when voiceprints are off', async () => {
    grantMicrophone();
    const started = vi.fn();
    const first = render(LiveSetupCard, {
      events: { start: (e: CustomEvent) => started(e.detail) },
    });
    await fireEvent.click(screen.getByRole('button', { name: /allow microphone access/i }));
    await waitFor(() => expect(screen.getByTestId('live-start')).not.toHaveAttribute('disabled'));
    await fireEvent.click(screen.getByTestId('live-start'));
    expect(started.mock.calls[0]?.[0].voiceprintConsent).toBe('declined');
    first.unmount();

    privacy.mockResolvedValue({ voiceprint_matching: { enabled: false } });
    grantMicrophone();
    render(LiveSetupCard, { events: { start: (e: CustomEvent) => started(e.detail) } });
    await waitFor(() => expect(screen.queryByTestId('voiceprint-consent')).toBeNull());
    await fireEvent.click(screen.getByRole('button', { name: /allow microphone access/i }));
    await waitFor(() => expect(screen.getByTestId('live-start')).not.toHaveAttribute('disabled'));
    await fireEvent.click(screen.getByTestId('live-start'));
    expect(started.mock.calls[1]?.[0].voiceprintConsent).toBe('unset');
  });

  it('says up front when no engine can give live text', async () => {
    listEngines.mockResolvedValue([]);
    render(LiveSetupCard);
    expect(await screen.findByTestId('live-no-engine-for-language')).toHaveTextContent(
      /live text isn't available/i
    );
  });

  it('does not say it while an engine covers the language', async () => {
    listEngines.mockResolvedValue([engine, { ...engine, engine: 'whisper' }]);
    render(LiveSetupCard);
    await waitFor(() => expect(screen.getByTestId('live-engine-whisper')).toBeEnabled());
    expect(screen.queryByTestId('live-no-engine-for-language')).toBeNull();
  });
});
