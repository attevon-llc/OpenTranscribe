/**
 * `adminSettings.ts` (`AdminSettingsApi`) is a thin wrapper over retry-config and
 * garbage-cleanup-config admin endpoints. Each call's wire shape is asserted
 * alongside the returned payload passing through unchanged.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const mockInstance = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: mockInstance }));

import { AdminSettingsApi } from './adminSettings';

beforeEach(() => {
  vi.clearAllMocks();
});

describe('retry config', () => {
  it('gets and updates the retry configuration', async () => {
    mockInstance.get.mockResolvedValue({
      data: { max_retries: 3, retry_limit_enabled: true },
    });
    const config = await AdminSettingsApi.getRetryConfig();
    expect(mockInstance.get).toHaveBeenCalledWith('/admin/settings/retry-config');
    expect(config.max_retries).toBe(3);

    mockInstance.put.mockResolvedValue({ data: { max_retries: 5, retry_limit_enabled: true } });
    const updated = await AdminSettingsApi.updateRetryConfig({ max_retries: 5 });
    expect(mockInstance.put).toHaveBeenCalledWith('/admin/settings/retry-config', {
      max_retries: 5,
    });
    expect(updated.max_retries).toBe(5);
  });
});

describe('garbage cleanup config', () => {
  it('gets and updates the garbage cleanup configuration', async () => {
    mockInstance.get.mockResolvedValue({
      data: { garbage_cleanup_enabled: true, max_word_length: 50 },
    });
    const config = await AdminSettingsApi.getGarbageCleanupConfig();
    expect(mockInstance.get).toHaveBeenCalledWith('/admin/settings/garbage-cleanup');
    expect(config.max_word_length).toBe(50);

    mockInstance.put.mockResolvedValue({
      data: { garbage_cleanup_enabled: false, max_word_length: 50 },
    });
    const updated = await AdminSettingsApi.updateGarbageCleanupConfig({
      garbage_cleanup_enabled: false,
    });
    expect(mockInstance.put).toHaveBeenCalledWith('/admin/settings/garbage-cleanup', {
      garbage_cleanup_enabled: false,
    });
    expect(updated.garbage_cleanup_enabled).toBe(false);
  });
});

describe('system auto-summary switch', () => {
  it('writes it as the query parameter the route reads (a body would be a 422)', async () => {
    mockInstance.put.mockResolvedValue({ data: { ai_summary_enabled: false, scope: 'system' } });
    const updated = await AdminSettingsApi.setSystemAiSummary(false);
    expect(mockInstance.put).toHaveBeenCalledWith('/admin/system/ai-summary', null, {
      params: { enabled: false },
    });
    expect(updated.ai_summary_enabled).toBe(false);
  });
});

describe('playback config', () => {
  it('gets and updates the playback configuration', async () => {
    mockInstance.get.mockResolvedValue({ data: { video_transcode: 'auto', max_height: 720 } });
    const config = await AdminSettingsApi.getPlaybackConfig();
    expect(mockInstance.get).toHaveBeenCalledWith('/admin/settings/playback');
    expect(config).toEqual({ video_transcode: 'auto', max_height: 720 });

    mockInstance.put.mockResolvedValue({ data: { video_transcode: 'off', max_height: 720 } });
    const updated = await AdminSettingsApi.updatePlaybackConfig({ video_transcode: 'off' });
    expect(mockInstance.put).toHaveBeenCalledWith('/admin/settings/playback', {
      video_transcode: 'off',
    });
    expect(updated.video_transcode).toBe('off');
  });
});
