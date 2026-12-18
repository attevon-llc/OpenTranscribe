import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/svelte';

vi.mock('$lib/axios', async () => (await import('$testMocks/serviceMocks')).axiosInstanceMock());
vi.mock('$stores/app/toast', async () =>
  (await import('$testMocks/serviceMocks')).toastStoreMock()
);
vi.mock('$stores/app/locale', async () => (await import('$testMocks/localeMocks')).keyLocaleEn());

import axiosInstance from '$lib/axios';
import EngineSettings from './EngineSettings.svelte';
import { fullLocalView, liteCloudView } from '$lib/settings/pipelineViewFixtures';

const get = vi.mocked(axiosInstance.get);
const post = vi.mocked(axiosInstance.post);

function settings(languages: string[] | undefined) {
  return {
    engine_families: { value: ['external', 'parakeet', 'whisper'], source: 'default' },
    boundary_smoothing_enabled: { value: true, source: 'default' },
    boundary_acoustic_recheck_enabled: { value: false, source: 'default' },
    boundary_acoustic_cosine_margin: { value: 0.05, source: 'default' },
    boundary_acoustic_max_word_dur: { value: 1.0, source: 'default' },
    ...(languages === undefined
      ? {}
      : {
          forced_alignment_languages: { value: languages, source: 'default' },
          forced_alignment_supported_languages: ['en'],
        }),
  };
}

function serve(languages: string[] | undefined, view: unknown = fullLocalView()) {
  get.mockImplementation(async (url: string) => ({
    data: url === '/user-settings/pipeline' ? view : settings(languages),
  }));
}

beforeEach(() => vi.clearAllMocks());

describe('EngineSettings — word timing (forced alignment)', () => {
  it('offers one toggle per supported language, off by default', async () => {
    serve([]);
    render(EngineSettings);
    const input = await waitFor(() => {
      const el = document.getElementById('forced-alignment-en') as HTMLInputElement | null;
      expect(el).not.toBeNull();
      return el as HTMLInputElement;
    });
    expect(input.checked).toBe(false);
    expect(screen.getByTestId('forced-alignment-help').textContent).toContain(
      'settings.engineSettings.forcedAlignmentHelp'
    );
  });

  it('turning a language on saves the list', async () => {
    serve([]);
    post.mockResolvedValue({ data: settings(['en']) } as never);
    render(EngineSettings);
    const input = await waitFor(() => {
      const el = document.getElementById('forced-alignment-en');
      expect(el).not.toBeNull();
      return el as HTMLInputElement;
    });
    await fireEvent.click(input);
    const save = screen.getByRole('button', { name: 'settings.engineSettings.save' });
    await waitFor(() => expect(save).toBeEnabled());
    await fireEvent.click(save);
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/admin/engine-settings/update', {
        forced_alignment_languages: ['en'],
      })
    );
  });

  it('is hidden on lite and against a server without the setting', async () => {
    serve(['en'], liteCloudView());
    const lite = render(EngineSettings);
    await waitFor(() =>
      expect(lite.container.querySelector('[data-testid="engine-lite-note"]')).not.toBeNull()
    );
    expect(lite.container.querySelector('#forced-alignment-en')).toBeNull();
    lite.unmount();

    serve(undefined);
    const old = render(EngineSettings);
    await waitFor(() =>
      expect(old.container.querySelector('#engine-family-whisper')).not.toBeNull()
    );
    expect(old.container.querySelector('#forced-alignment-en')).toBeNull();
  });
});
