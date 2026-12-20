/** The System statistics data: the capability gate, the first-load and refresh flags, the GPU retry and the window events. */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { get } from 'svelte/store';

const loaders = vi.hoisted(() => ({
  fetchSystemStats: vi.fn(),
  initialSystemStats: vi.fn(() => ({ system: { gpus: [] }, marker: 'initial' })),
}));
vi.mock('$lib/settings/adminLoaders', () => loaders);
vi.mock('$stores/locale');
vi.mock('$stores/toast');

import { createAdminStats } from './adminStatsState';
import { toastStore } from '$stores/toast';

const result = (gpus: unknown[] = [], extra: Record<string, unknown> = {}) => ({
  stats: { system: { gpus }, marker: 'loaded' },
  indexStatus: null,
  indexHealth: null,
  ...extra,
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
});
afterEach(() => vi.useRealTimers());

describe('createAdminStats', () => {
  it('starts from the placeholder stats', () => {
    const stats = createAdminStats(() => true);
    expect(get(stats).stats).toMatchObject({ marker: 'initial' });
  });

  it('does not ask while the capability gate is closed', async () => {
    const stats = createAdminStats(() => false);
    await stats.load();
    expect(loaders.fetchSystemStats).not.toHaveBeenCalled();
  });

  it('shows loading on the first load and refreshing afterwards', async () => {
    loaders.fetchSystemStats.mockResolvedValue(result());
    const stats = createAdminStats(() => true);
    const first = stats.load();
    expect(get(stats)).toMatchObject({ loading: true, refreshing: false });
    await first;
    expect(get(stats)).toMatchObject({ loading: false, stats: { marker: 'loaded' } });
    const second = stats.load();
    expect(get(stats)).toMatchObject({ loading: false, refreshing: true });
    await second;
    expect(get(stats).refreshing).toBe(false);
  });

  it('keeps the previous index cards when a load brings none', async () => {
    const status = { ok: true };
    loaders.fetchSystemStats.mockResolvedValueOnce(result([], { indexStatus: status }));
    const stats = createAdminStats(() => true);
    await stats.load();
    loaders.fetchSystemStats.mockResolvedValueOnce(result());
    await stats.load();
    expect(get(stats).searchIndexStatus).toBe(status);
  });

  it('retries once, 5 s later, while a GPU is still loading', async () => {
    loaders.fetchSystemStats.mockResolvedValue(result([{ loading: true }]));
    const stats = createAdminStats(() => true);
    await stats.load();
    await vi.advanceTimersByTimeAsync(4999);
    expect(loaders.fetchSystemStats).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(loaders.fetchSystemStats).toHaveBeenCalledTimes(2);
  });

  it('toasts a failed load and clears the flags', async () => {
    loaders.fetchSystemStats.mockRejectedValue(new Error('down'));
    const stats = createAdminStats(() => true);
    await stats.load();
    expect(toastStore.error).toHaveBeenCalledTimes(1);
    expect(get(stats)).toMatchObject({ loading: false, refreshing: false });
  });

  it('replaces the GPU list from a broadcast, accepting one GPU or a list', () => {
    const stats = createAdminStats(() => true);
    stats.onGpuStats(new CustomEvent('gpu-stats-updated', { detail: [{ id: 1 }, { id: 2 }] }));
    expect(get(stats).stats.system.gpus).toHaveLength(2);
    stats.onGpuStats(new CustomEvent('gpu-stats-updated', { detail: { id: 3 } }));
    expect(get(stats).stats.system.gpus).toEqual([{ id: 3 }]);
  });

  it('keeps one entry per engine, with a value the board does not report left as text', () => {
    const engines = [
      { engine: 'ot-engine', available: true, name: 'NVIDIA RTX 3080 Ti', memory_total: '12 GB' },
      {
        engine: 'ot-engine-b',
        available: true,
        name: 'NVIDIA RTX A6000',
        memory_total: 'not reported',
      },
    ];
    const stats = createAdminStats(() => true);
    stats.onGpuStats(new CustomEvent('gpu-stats-updated', { detail: engines }));
    expect(get(stats).stats.system.gpus).toEqual(engines);
  });

  it('refreshes after a reindex only if stats were loaded before', async () => {
    loaders.fetchSystemStats.mockResolvedValue(result());
    const stats = createAdminStats(() => true);
    stats.onReindexComplete();
    expect(loaders.fetchSystemStats).not.toHaveBeenCalled();
    await stats.load();
    stats.onReindexComplete();
    expect(loaders.fetchSystemStats).toHaveBeenCalledTimes(2);
  });
});
