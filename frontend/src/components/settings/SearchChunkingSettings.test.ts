/**
 * Settings > Search > Transcript chunking: the admin control for `search.chunk_target_words` and
 * `search.chunk_overlap_words` (`GET`/`PUT /search/chunking`).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
const http = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: http }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));

import SearchChunkingSettings from './SearchChunkingSettings.svelte';

const CONFIG = {
  target_words: 200,
  overlap_words: 40,
  default_target_words: 200,
  default_overlap_words: 40,
  target_words_min: 50,
  target_words_max: 1000,
  overlap_words_min: 0,
  overlap_words_max: 200,
};

beforeEach(() => {
  vi.clearAllMocks();
  http.get.mockResolvedValue({ data: CONFIG });
});

async function loaded(
  props: Record<string, unknown> = {},
  events: Record<string, () => void> = {}
) {
  const view = render(SearchChunkingSettings, { props, events } as never);
  const target = (await view.findByLabelText(
    'settings.search.chunkTargetLabel'
  )) as HTMLInputElement;
  const overlap = view.getByLabelText('settings.search.chunkOverlapLabel') as HTMLInputElement;
  return { view, target, overlap };
}

describe('SearchChunkingSettings', () => {
  it('shows the stored values and keeps both save buttons disabled until one changes', async () => {
    const { view, target, overlap } = await loaded();

    expect(http.get).toHaveBeenCalledWith('/search/chunking');
    expect(target.value).toBe('200');
    expect(overlap.value).toBe('40');
    expect(view.getByRole('button', { name: 'common.save' })).toBeDisabled();
    expect(
      view.getByRole('button', { name: 'settings.search.chunkingSaveAndReindex' })
    ).toBeDisabled();
  });

  it('saves both values together and tells the parent to reload', async () => {
    http.put.mockResolvedValue({ data: { ...CONFIG, target_words: 300, overlap_words: 60 } });
    const saved = vi.fn();
    const { view, target, overlap } = await loaded({}, { saved });

    await fireEvent.input(target, { target: { value: '300' } });
    await fireEvent.input(overlap, { target: { value: '60' } });
    await fireEvent.click(view.getByRole('button', { name: 'common.save' }));

    await waitFor(() =>
      expect(http.put).toHaveBeenCalledWith('/search/chunking', {
        target_words: 300,
        overlap_words: 60,
      })
    );
    await waitFor(() => expect(saved).toHaveBeenCalled());
    expect(toast.success).toHaveBeenCalledWith('settings.search.chunkingSaved');
  });

  it('Save and reindex all also asks the parent to start the reindex', async () => {
    http.put.mockResolvedValue({ data: { ...CONFIG, target_words: 300 } });
    const reindex = vi.fn();
    const { view, target } = await loaded({}, { reindex });

    await fireEvent.input(target, { target: { value: '300' } });
    await fireEvent.click(
      view.getByRole('button', { name: 'settings.search.chunkingSaveAndReindex' })
    );

    await waitFor(() => expect(reindex).toHaveBeenCalled());
  });

  it('refuses an overlap that is not below the chunk size', async () => {
    const { view, overlap } = await loaded();

    await fireEvent.input(overlap, { target: { value: '200' } });
    await fireEvent.input(
      view.getByLabelText('settings.search.chunkTargetLabel') as HTMLInputElement,
      { target: { value: '100' } }
    );

    expect(view.getByRole('alert')).toHaveTextContent('settings.search.chunkingInvalid');
    expect(view.getByRole('button', { name: 'common.save' })).toBeDisabled();
  });

  it('cannot start a second reindex while one runs', async () => {
    const { view, target } = await loaded({ reindexing: true });

    await fireEvent.input(target, { target: { value: '300' } });

    expect(
      view.getByRole('button', { name: 'settings.search.chunkingSaveAndReindex' })
    ).toBeDisabled();
    expect(view.getByRole('button', { name: 'common.save' })).toBeEnabled();
  });
});
