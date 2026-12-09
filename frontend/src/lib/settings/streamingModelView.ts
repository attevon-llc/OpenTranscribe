/**
 * What a live streaming model row in the model library shows, as plain data.
 *
 * The server says whether the licence is accepted, whether the engine has the model installed and
 * the install it runs, and whether the engine serves live sessions on the model (`serving`, null
 * when the engine could not be asked); this only maps those facts to a status, a badge variant
 * and whether the row offers the licence, Install, Cancel, Remove or the restart hint.
 */
import type { StreamingModelEntry } from '$lib/api/localModels';
import { errorKeyFor, isInstallActive } from '$lib/settings/localModelView';

type StreamingStatus =
  | 'serving'
  | 'licenceNeeded'
  | 'installing'
  | 'installedNotServed'
  | 'notInstalled'
  | 'unknown';

export interface StreamingRowView {
  status: StreamingStatus;
  statusKey: string;
  variant: 'success' | 'info' | 'warning' | 'default';
  /** The licence has not been accepted: the row offers Review licence. */
  showReviewLicence: boolean;
  /** Accepted and not installed: the row offers Install. */
  showInstall: boolean;
  showCancel: boolean;
  /** 0-100 while downloading with a known size, else null. */
  percent: number | null;
  /** Installed since the engine started: it serves the model after a restart. */
  showRestartHint: boolean;
  /**
   * Installed and not yet serving live sessions: the row offers Remove. A model the engine
   * serves keeps its files while the engine runs.
   */
  showUninstall: boolean;
  errorKey: string | null;
}

const STATUS: Record<StreamingStatus, Pick<StreamingRowView, 'statusKey' | 'variant'>> = {
  serving: { statusKey: 'settings.localModels.streaming.status.serving', variant: 'success' },
  licenceNeeded: { statusKey: 'settings.localModels.licence.required', variant: 'warning' },
  installing: { statusKey: 'settings.localModels.status.installing', variant: 'info' },
  installedNotServed: {
    statusKey: 'settings.localModels.status.installedNotServed',
    variant: 'info',
  },
  notInstalled: { statusKey: 'settings.localModels.status.notInstalled', variant: 'default' },
  unknown: { statusKey: 'settings.localModels.streaming.status.unknown', variant: 'default' },
};

function statusOf(entry: StreamingModelEntry): StreamingStatus {
  if (entry.serving) return 'serving';
  if (entry.licence_acceptance_required && !entry.licence_accepted) return 'licenceNeeded';
  if (isInstallActive(entry.install)) return 'installing';
  if (entry.installed) return 'installedNotServed';
  return entry.serving === null ? 'unknown' : 'notInstalled';
}

export function streamingRowView(entry: StreamingModelEntry): StreamingRowView {
  const status = statusOf(entry);
  const job = entry.install ?? null;
  return {
    status,
    ...STATUS[status],
    showReviewLicence: status === 'licenceNeeded',
    showInstall: status === 'notInstalled',
    showCancel: status === 'installing',
    percent: status === 'installing' && job?.status === 'pulling' ? job.percent ?? null : null,
    showRestartHint: status === 'installedNotServed',
    showUninstall: status === 'installedNotServed',
    errorKey: job?.status === 'failed' ? errorKeyFor(job.error_code) : null,
  };
}
