/**
 * What a live streaming model row in the model library shows, as plain data.
 *
 * The server says whether the licence is accepted and whether the engine serves live sessions on
 * the model (`serving`, null when the engine could not be asked); this only maps those facts to a
 * status, a badge variant and whether the row offers the licence or the install step.
 */
import type { StreamingModelEntry } from '$lib/api/localModels';

export type StreamingStatus = 'serving' | 'installPending' | 'licenceNeeded' | 'unknown';

export interface StreamingRowView {
  status: StreamingStatus;
  statusKey: string;
  variant: 'success' | 'info' | 'warning' | 'default';
  /** The licence has not been accepted: the row offers Review licence. */
  showReviewLicence: boolean;
  /** Accepted but the engine does not run it: the row says how to install it. */
  showInstallHint: boolean;
}

const STATUS: Record<StreamingStatus, Pick<StreamingRowView, 'statusKey' | 'variant'>> = {
  serving: { statusKey: 'settings.localModels.streaming.status.serving', variant: 'success' },
  installPending: {
    statusKey: 'settings.localModels.streaming.status.installPending',
    variant: 'info',
  },
  licenceNeeded: { statusKey: 'settings.localModels.licence.required', variant: 'warning' },
  unknown: { statusKey: 'settings.localModels.streaming.status.unknown', variant: 'default' },
};

function statusOf(entry: StreamingModelEntry): StreamingStatus {
  if (entry.serving) return 'serving';
  if (entry.licence_acceptance_required && !entry.licence_accepted) return 'licenceNeeded';
  return entry.serving === null ? 'unknown' : 'installPending';
}

export function streamingRowView(entry: StreamingModelEntry): StreamingRowView {
  const status = statusOf(entry);
  return {
    status,
    ...STATUS[status],
    showReviewLicence: status === 'licenceNeeded',
    showInstallHint: status === 'installPending' || status === 'unknown',
  };
}
