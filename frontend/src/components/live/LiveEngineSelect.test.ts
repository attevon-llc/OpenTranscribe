import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/svelte';
import type { LiveEngineInfo } from '$lib/api/live';
import LiveEngineSelect from '$components/live/LiveEngineSelect.svelte';

vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).englishLocale());
const open = vi.fn();
vi.mock('$stores/settings/settingsModalStore', () => ({
  settingsModalStore: { open: (...a: unknown[]) => open(...a) },
}));

const info = (over: Partial<LiveEngineInfo> & Pick<LiveEngineInfo, 'engine'>): LiveEngineInfo => ({
  installed: true,
  licence_accepted: true,
  languages: ['en'],
  latency_class: 'medium',
  capacity_free: 1,
  ...over,
});

describe('LiveEngineSelect', () => {
  it('disables NVIDIA streaming without a licence acceptance and says why', async () => {
    render(LiveEngineSelect, {
      props: {
        engines: [
          info({ engine: 'nvidia_streaming', licence_accepted: false, latency_class: 'low' }),
        ],
      },
    });
    expect(screen.getByTestId('live-engine-nvidia_streaming')).toBeDisabled();
    expect(screen.getByTestId('live-engine-reason-nvidia_streaming')).toHaveTextContent(/licence/i);
    await fireEvent.click(
      screen.getAllByRole('button', { name: /manage models/i })[0] as HTMLElement
    );
    expect(open).toHaveBeenCalledWith('transcription');
  });

  it('enables NVIDIA streaming once the licence is accepted', () => {
    render(LiveEngineSelect, {
      props: {
        engines: [info({ engine: 'nvidia_streaming', latency_class: 'low' })],
        language: 'en',
      },
    });
    expect(screen.getByTestId('live-engine-nvidia_streaming')).toBeEnabled();
  });

  it('offers only Whisper for "Detect automatically" and says why for the others', () => {
    render(LiveEngineSelect, {
      props: {
        engines: [
          info({ engine: 'parakeet', languages: ['en', 'de'] }),
          info({ engine: 'whisper', latency_class: 'high', languages: ['en', 'de'] }),
        ],
        language: 'auto',
      },
    });
    expect(screen.getByTestId('live-engine-parakeet')).toBeDisabled();
    expect(screen.getByTestId('live-engine-reason-parakeet')).toBeInTheDocument();
    expect(screen.getByTestId('live-engine-whisper')).toBeEnabled();
  });

  it('notes the higher latency of Whisper, and only of Whisper', () => {
    render(LiveEngineSelect, {
      props: {
        engines: [info({ engine: 'parakeet' }), info({ engine: 'whisper', latency_class: 'high' })],
      },
    });
    expect(screen.getAllByTestId('live-engine-latency-note')).toHaveLength(1);
  });

  it('falls back to Auto when the language leaves the chosen engine behind', async () => {
    const { rerender } = render(LiveEngineSelect, {
      props: {
        engines: [
          info({ engine: 'parakeet', languages: ['en', 'de'] }),
          info({ engine: 'whisper', languages: ['en'] }),
        ],
        language: 'de',
        value: 'parakeet',
      },
    });
    expect(screen.getByTestId('live-engine-parakeet')).toBeChecked();
    await rerender({ language: 'fr' });
    await vi.waitFor(() => expect(screen.getByTestId('live-engine-auto')).toBeChecked());
  });
});
