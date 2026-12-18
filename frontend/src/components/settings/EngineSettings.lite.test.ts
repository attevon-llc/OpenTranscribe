import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, waitFor } from '@testing-library/svelte';

vi.mock('$lib/axios', async () => (await import('$testMocks/serviceMocks')).axiosInstanceMock());
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocale());

import axiosInstance from '$lib/axios';
import EngineSettings from './EngineSettings.svelte';
import { fullLocalView, liteCloudView } from '$lib/settings/pipelineViewFixtures';

const get = vi.mocked(axiosInstance.get);
const SETTINGS = {
  boundary_smoothing_enabled: { value: true, source: 'default' },
  boundary_acoustic_recheck_enabled: { value: false, source: 'default' },
  boundary_acoustic_cosine_margin: { value: 0.05, source: 'default' },
  boundary_acoustic_max_word_dur: { value: 1.0, source: 'default' },
  engine_families: { value: ['external', 'parakeet', 'whisper'], source: 'default' },
};

function serve(view: unknown) {
  get.mockImplementation(async (url: string) => ({
    data: url === '/user-settings/pipeline' ? view : SETTINGS,
  }));
}

beforeEach(() => vi.clearAllMocks());

describe('EngineSettings on lite', () => {
  it('replaces the engine family switches with the read-only reason', async () => {
    serve(liteCloudView());
    const { container } = render(EngineSettings);
    await waitFor(() =>
      expect(container.querySelector('[data-testid="engine-lite-note"]')?.textContent).toContain(
        'settings.pipeline.issue.local_asr_unavailable'
      )
    );
    expect(container.querySelector('#engine-family-whisper')).toBeNull();
    // Boundary smoothing still applies to any diarized transcript, so it stays editable.
    expect(container.querySelector('#boundary-smoothing-input')).not.toBeNull();
  });

  it('keeps the family switches on a full deployment', async () => {
    serve(fullLocalView());
    const { container } = render(EngineSettings);
    await waitFor(() => expect(container.querySelector('#engine-family-whisper')).not.toBeNull());
    expect(container.querySelector('[data-testid="engine-lite-note"]')).toBeNull();
  });
});
