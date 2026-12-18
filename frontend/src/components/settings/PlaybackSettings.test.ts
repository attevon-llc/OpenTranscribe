/**
 * Settings > Data & Storage > Media cache > Media playback: the admin controls for
 * `playback.video_transcode`, `playback.max_height`, `playback.video_encoder` and
 * `playback.storage_mode`, read and written through `GET`/`PUT /admin/settings/playback`, and the
 * backfill that stores a render of every existing video (`POST /admin/playback/pre-render`).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, waitFor } from '@testing-library/svelte';

vi.mock('$stores/app/locale', async () =>
  (await import('$testMocks/localeMocks')).keyLocale({ code: 'en' })
);
const api = vi.hoisted(() => ({
  getPlaybackConfig: vi.fn(),
  updatePlaybackConfig: vi.fn(),
  startPreRenderBackfill: vi.fn(),
}));
vi.mock('$lib/api/adminSettings', () => ({ AdminSettingsApi: api }));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('$stores/app/toast', () => ({ toastStore: toast }));

import PlaybackSettings from './PlaybackSettings.svelte';

const CONFIG = {
  video_transcode: 'auto',
  max_height: 720,
  video_encoder: 'auto',
  storage_mode: 'on_demand',
};

beforeEach(() => {
  vi.clearAllMocks();
  api.getPlaybackConfig.mockResolvedValue(CONFIG);
});

async function loaded() {
  const view = render(PlaybackSettings);
  const transcode = (await view.findByLabelText(
    'settings.playback.transcodeLabel'
  )) as HTMLSelectElement;
  const height = view.getByLabelText('settings.playback.maxHeightLabel') as HTMLSelectElement;
  return { view, transcode, height, save: view.getByRole('button', { name: 'common.save' }) };
}

describe('PlaybackSettings', () => {
  it('shows the stored values and leaves Save disabled until one changes', async () => {
    const { transcode, height, save } = await loaded();

    expect(transcode.value).toBe('auto');
    expect(height.value).toBe('720');
    expect(save).toBeDisabled();
  });

  it('offers 480, 720 and 1080 as the picture height', async () => {
    const { height } = await loaded();
    expect([...height.options].map((o) => o.value)).toEqual(['480', '720', '1080']);
  });

  it('saves only what changed, as numbers, and shows the stored answer', async () => {
    api.updatePlaybackConfig.mockResolvedValue({ ...CONFIG, max_height: 1080 });
    const { height, save, view } = await loaded();

    await fireEvent.change(height, { target: { value: '1080' } });
    await fireEvent.click(save);

    await waitFor(() =>
      expect(api.updatePlaybackConfig).toHaveBeenCalledWith({ max_height: 1080 })
    );
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('settings.playback.saved'));
    expect(view.getByRole('button', { name: 'common.save' })).toBeDisabled();
  });

  it('turns video conversion off', async () => {
    api.updatePlaybackConfig.mockResolvedValue({ ...CONFIG, video_transcode: 'off' });
    const { transcode, save } = await loaded();

    await fireEvent.change(transcode, { target: { value: 'off' } });
    await fireEvent.click(save);

    await waitFor(() =>
      expect(api.updatePlaybackConfig).toHaveBeenCalledWith({ video_transcode: 'off' })
    );
  });

  it('saves the encoder choice on its own', async () => {
    api.updatePlaybackConfig.mockResolvedValue({ ...CONFIG, video_encoder: 'cpu' });
    const { view, save } = await loaded();
    const encoder = view.getByLabelText('settings.playback.encoderLabel') as HTMLSelectElement;
    expect([...encoder.options].map((o) => o.value)).toEqual(['auto', 'cpu']);

    await fireEvent.change(encoder, { target: { value: 'cpu' } });
    await fireEvent.click(save);

    await waitFor(() =>
      expect(api.updatePlaybackConfig).toHaveBeenCalledWith({ video_encoder: 'cpu' })
    );
  });

  it('saves the storage mode on its own', async () => {
    api.updatePlaybackConfig.mockResolvedValue({ ...CONFIG, storage_mode: 'pre_render' });
    const { view, save } = await loaded();
    const mode = view.getByLabelText('settings.playback.storageModeLabel') as HTMLSelectElement;
    expect([...mode.options].map((o) => o.value)).toEqual(['on_demand', 'pre_render']);

    await fireEvent.change(mode, { target: { value: 'pre_render' } });
    await fireEvent.click(save);

    await waitFor(() =>
      expect(api.updatePlaybackConfig).toHaveBeenCalledWith({ storage_mode: 'pre_render' })
    );
  });

  describe('converting the existing videos', () => {
    it('is off while the stored mode is on-demand, even when pre-render is picked but unsaved', async () => {
      const { view } = await loaded();
      const run = view.getByRole('button', { name: 'settings.playback.backfillRun' });
      expect(run).toBeDisabled();

      const mode = view.getByLabelText('settings.playback.storageModeLabel');
      await fireEvent.change(mode, { target: { value: 'pre_render' } });

      expect(run).toBeDisabled();
    });

    it('queues one pass once pre-render is stored', async () => {
      api.getPlaybackConfig.mockResolvedValue({ ...CONFIG, storage_mode: 'pre_render' });
      api.startPreRenderBackfill.mockResolvedValue({ status: 'queued' });
      const { view } = await loaded();
      const run = view.getByRole('button', { name: 'settings.playback.backfillRun' });
      expect(run).toBeEnabled();

      await fireEvent.click(run);

      await waitFor(() => expect(api.startPreRenderBackfill).toHaveBeenCalledTimes(1));
      await waitFor(() =>
        expect(toast.success).toHaveBeenCalledWith('settings.playback.backfillQueued')
      );
      expect(run).toBeEnabled();
    });

    it('reports a failed start', async () => {
      api.getPlaybackConfig.mockResolvedValue({ ...CONFIG, storage_mode: 'pre_render' });
      api.startPreRenderBackfill.mockRejectedValue(new Error('boom'));
      const { view } = await loaded();

      await fireEvent.click(view.getByRole('button', { name: 'settings.playback.backfillRun' }));

      await waitFor(() => expect(toast.error).toHaveBeenCalled());
    });
  });

  it('reports a failed save and keeps the edit', async () => {
    api.updatePlaybackConfig.mockRejectedValue(new Error('boom'));
    const { height, save } = await loaded();

    await fireEvent.change(height, { target: { value: '480' } });
    await fireEvent.click(save);

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    expect(height.value).toBe('480');
    expect(save).not.toBeDisabled();
  });

  it('reports a failed load instead of showing made-up values', async () => {
    api.getPlaybackConfig.mockRejectedValue(new Error('boom'));
    render(PlaybackSettings);

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('settings.playback.loadFailed'));
  });
});
