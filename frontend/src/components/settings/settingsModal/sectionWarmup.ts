/**
 * Background warm-up of the sections the user is not looking at (code on idle, a few cheap
 * reads), for the sections this user can open only. Restarts when the visible set changes;
 * cancelled on close and destroy.
 */
import { startIdlePrefetch, type PrefetchRole } from '$lib/settings/sectionLoaders';
import { invalidateSectionData, SectionDataKey } from '$lib/settings/sectionData';
import type { SettingsSection } from '$stores/settingsModalStore';

export interface SectionWarmup {
  /** `key` is `<role>|<id,id,...>`, or empty while the modal is closed. */
  sync(key: string, role: PrefetchRole, activeSection: () => SettingsSection): void;
  cancel(): void;
}

export function createSectionWarmup(): SectionWarmup {
  let appliedKey = '';
  let cancelRun: (() => void) | null = null;

  function cancel() {
    cancelRun?.();
    cancelRun = null;
  }

  return {
    cancel,
    sync(key, role, activeSection) {
      if (key === appliedKey) return;
      appliedKey = key;
      cancel();
      if (!key) return;
      const ids = key.slice(key.indexOf('|') + 1).split(',') as SettingsSection[];
      // Let the section the user opened on paint first.
      const timer = window.setTimeout(() => {
        cancelRun = startIdlePrefetch(ids, role, activeSection());
      }, 400);
      cancelRun = () => window.clearTimeout(timer);
    },
  };
}

/**
 * The pipeline overview is derived from other sections' settings; a save elsewhere (dirty to
 * clean) makes the remembered copy wrong, so drop it. The overview still refreshes on every visit.
 */
export function createPipelineOverviewGuard(): (anyDirty: boolean) => void {
  let hadDirty = false;
  return (anyDirty) => {
    if (hadDirty && !anyDirty) invalidateSectionData(SectionDataKey.pipeline);
    hadDirty = anyDirty;
  };
}
