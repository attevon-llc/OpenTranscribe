/**
 * Has the batch pass that refines a live session's transcript finished?
 *
 * The answer comes from the file-status notifications the page already receives over the
 * realtime socket (`$stores/websocket`), the same ones the file page folds into its own state,
 * so no request is polled.
 */
import { COMPLETED_STATUSES, statusOf } from '$lib/fileDetail/notificationHandler';
import type { Notification } from '$stores/websocket';

/** True when the newest `transcription_status` notification of `fileUuid` says it completed. */
export function isRefinementComplete(
  notifications: readonly Notification[],
  fileUuid: string
): boolean {
  let newest: Notification | null = null;
  for (const n of notifications) {
    if (n.type !== 'transcription_status' || String(n.data?.file_id) !== fileUuid) continue;
    if (!newest || new Date(n.timestamp).getTime() >= new Date(newest.timestamp).getTime()) {
      newest = n;
    }
  }
  const status = newest ? statusOf(newest) : undefined;
  return status !== undefined && COMPLETED_STATUSES.has(status);
}
