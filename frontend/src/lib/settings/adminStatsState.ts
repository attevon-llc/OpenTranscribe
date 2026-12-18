/**
 * The Settings modal's System statistics data: the stats payload, the search-index cards beside it,
 * and the refresh rules (a GPU still loading is retried once after 5 s; a finished reindex refreshes
 * what is already shown; live GPU broadcasts replace the GPU list in place).
 *
 * A per-modal factory. `isAllowed` is the capability gate: cloud builds hide hardware stats, and
 * capabilities are fail-open until their fetch resolves, so the call is skipped rather than 404ing.
 */
import { get, writable, type Readable } from 'svelte/store';
import { t } from '$stores/locale';
import { toastStore } from '$stores/toast';
import { getErrorMessage } from '$lib/utils/apiError';
import {
  fetchSystemStats,
  initialSystemStats,
  type SearchHealthStatus,
  type SearchIndexStatus,
  type SystemStats,
} from '$lib/settings/adminLoaders';

export interface AdminStatsState {
  stats: SystemStats;
  loading: boolean;
  /** A reload while stats are already shown (no skeleton). */
  refreshing: boolean;
  searchIndexStatus: SearchIndexStatus | null;
  searchHealthStatus: SearchHealthStatus | null;
}

export interface AdminStats extends Readable<AdminStatsState> {
  load(): Promise<void>;
  /** `gpu-stats-updated` window event: replace the GPU list. */
  onGpuStats(event: Event): void;
  /** `reindex-complete` window event: refresh if stats were ever loaded. */
  onReindexComplete(): void;
}

const GPU_RETRY_MS = 5000;

export function createAdminStats(isAllowed: () => boolean): AdminStats {
  const state = writable<AdminStatsState>({
    stats: initialSystemStats(get(t)),
    loading: false,
    refreshing: false,
    searchIndexStatus: null,
    searchHealthStatus: null,
  });
  let initialLoaded = false;
  let gpuRetryScheduled = false;

  async function load() {
    if (!isAllowed()) return;
    state.update((s) => (initialLoaded ? { ...s, refreshing: true } : { ...s, loading: true }));
    try {
      const result = await fetchSystemStats();
      initialLoaded = true;
      state.update((s) => ({
        ...s,
        stats: result.stats,
        searchIndexStatus: result.indexStatus ?? s.searchIndexStatus,
        searchHealthStatus: result.indexHealth ?? s.searchHealthStatus,
      }));
      if (result.stats?.system?.gpus?.[0]?.loading && !gpuRetryScheduled) {
        gpuRetryScheduled = true;
        setTimeout(() => {
          gpuRetryScheduled = false;
          void load();
        }, GPU_RETRY_MS);
      }
    } catch (err: unknown) {
      console.error('Error loading stats:', err);
      toastStore.error(getErrorMessage(err, get(t)('settings.toast.statisticsLoadFailed')));
    } finally {
      state.update((s) => ({ ...s, loading: false, refreshing: false }));
    }
  }

  function onGpuStats(event: Event) {
    const gpuData = (event as CustomEvent).detail;
    const current = get(state).stats;
    if (gpuData && current?.system) {
      const gpus = Array.isArray(gpuData) ? gpuData : [gpuData];
      // SystemStatisticsPanel clamps its own GPU index reactively on count change.
      state.update((s) => ({ ...s, stats: { ...current, system: { ...current.system, gpus } } }));
    }
  }

  function onReindexComplete() {
    if (initialLoaded) void load();
  }

  return { subscribe: state.subscribe, load, onGpuStats, onReindexComplete };
}
