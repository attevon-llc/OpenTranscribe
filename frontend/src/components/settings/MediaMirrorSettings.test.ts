/**
 * Media mirror settings (admin): load the server state, edit, save only what changed, and keep
 * the S3 secret write-only. A failed load or save is reported and never leaves the form lying.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';

vi.mock('$stores/locale', async () =>
  (await import('$testMocks/localeMocks')).englishLocale({ code: 'en' })
);
vi.mock('$stores/toast');

const api = vi.hoisted(() => ({
  getMediaMirrorSettings: vi.fn(),
  updateMediaMirrorSettings: vi.fn(),
  runMediaMirrorNow: vi.fn(),
  testMirrorS3Connection: vi.fn(),
}));
vi.mock('$lib/api/mediaMirrorApi', () => api);

import MediaMirrorSettings from './MediaMirrorSettings.svelte';
import { toastStore } from '$stores/toast';
import type { MediaMirrorSettings as Settings } from '$lib/api/mediaMirrorApi';
import { defined } from '$testMocks/defined';

const toast = vi.mocked(toastStore);

const server = (over: Partial<Settings> = {}): Settings => ({
  enabled: false,
  schedule: '30 3 * * *',
  destination_type: 'local',
  destination: '/media-mirror',
  throttle_ms: 0,
  s3_endpoint_url: '',
  s3_region: '',
  s3_bucket: '',
  s3_prefix: 'opentranscribe-media/',
  s3_access_key_id: '',
  s3_secret_key_set: false,
  destination_status: { destination: '/media-mirror', exists: true, writable: true, mounted: true },
  s3_status: null,
  running: false,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(console, 'error').mockImplementation(() => {});
});

const saveButton = () => screen.getByRole('button', { name: 'Save' });

describe('MediaMirrorSettings', () => {
  it('loads the server values into the form and keeps Save disabled until something changes', async () => {
    api.getMediaMirrorSettings.mockResolvedValue(server({ schedule: '0 1 * * *' }));
    render(MediaMirrorSettings);

    const schedule = (await screen.findByLabelText('Schedule (cron)')) as HTMLInputElement;
    expect(schedule.value).toBe('0 1 * * *');
    expect(saveButton()).toBeDisabled();
  });

  it('saves an edited schedule through the update call and confirms', async () => {
    api.getMediaMirrorSettings.mockResolvedValue(server());
    api.updateMediaMirrorSettings.mockResolvedValue(server({ schedule: '5 5 * * *' }));
    render(MediaMirrorSettings);

    const schedule = await screen.findByLabelText('Schedule (cron)');
    await fireEvent.input(schedule, { target: { value: '5 5 * * *' } });
    expect(saveButton()).toBeEnabled();
    await fireEvent.click(saveButton());

    await waitFor(() => expect(api.updateMediaMirrorSettings).toHaveBeenCalledTimes(1));
    const sent = defined(api.updateMediaMirrorSettings.mock.calls[0])[0];
    expect(sent.schedule).toBe('5 5 * * *');
    expect(sent).not.toHaveProperty('s3_secret_key');
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Media mirror settings saved.'));
    await waitFor(() => expect(saveButton()).toBeDisabled());
  });

  it('sends the S3 secret only when one was typed, and never shows a stored one', async () => {
    api.getMediaMirrorSettings.mockResolvedValue(
      server({ destination_type: 's3', s3_bucket: 'b', s3_secret_key_set: true })
    );
    api.updateMediaMirrorSettings.mockResolvedValue(
      server({ destination_type: 's3', s3_bucket: 'b', s3_secret_key_set: true })
    );
    render(MediaMirrorSettings);

    const secret = (await screen.findByLabelText('Secret access key')) as HTMLInputElement;
    expect(secret.value).toBe('');
    await fireEvent.input(secret, { target: { value: 'hunter2' } });
    await fireEvent.click(saveButton());

    await waitFor(() => expect(api.updateMediaMirrorSettings).toHaveBeenCalled());
    expect(defined(api.updateMediaMirrorSettings.mock.calls[0])[0].s3_secret_key).toBe('hunter2');
    await waitFor(() =>
      expect((screen.getByLabelText('Secret access key') as HTMLInputElement).value).toBe('')
    );
  });

  it('shows the server detail when the save is refused', async () => {
    api.getMediaMirrorSettings.mockResolvedValue(server());
    api.updateMediaMirrorSettings.mockRejectedValue({
      response: { data: { detail: 'Invalid cron expression' } },
    });
    render(MediaMirrorSettings);

    await fireEvent.input(await screen.findByLabelText('Schedule (cron)'), {
      target: { value: 'nope' },
    });
    await fireEvent.click(saveButton());

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Invalid cron expression'));
    expect(toast.success).not.toHaveBeenCalled();
    expect(saveButton()).toBeEnabled();
  });

  it('falls back to the generic message when the save error has no detail', async () => {
    api.getMediaMirrorSettings.mockResolvedValue(server());
    api.updateMediaMirrorSettings.mockRejectedValue(new Error('network'));
    render(MediaMirrorSettings);

    await fireEvent.input(await screen.findByLabelText('Schedule (cron)'), {
      target: { value: 'x' },
    });
    await fireEvent.click(saveButton());

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Failed to save media mirror settings.')
    );
  });

  it('reports a failed load', async () => {
    api.getMediaMirrorSettings.mockRejectedValue(new Error('500'));
    render(MediaMirrorSettings);

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Failed to load media mirror settings.')
    );
  });

  it('warns when the mirror is enabled but the folder is not mounted', async () => {
    api.getMediaMirrorSettings.mockResolvedValue(
      server({
        enabled: true,
        destination_status: {
          destination: '/media-mirror',
          exists: false,
          writable: false,
          mounted: false,
        },
      })
    );
    render(MediaMirrorSettings);

    expect(
      await screen.findByText(/The destination \/media-mirror is not a writable mount/)
    ).toBeInTheDocument();
  });
});
