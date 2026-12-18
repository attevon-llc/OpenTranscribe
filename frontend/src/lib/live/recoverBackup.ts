/**
 * Hands the browser's own recording of a lost live session to `POST /api/live/sessions/{uuid}/recover`.
 *
 * Timing: with no checkpoint or archive on the server, the sweeper removes the empty session after
 * `live.abandon_after_s` (default 120 s), so the backup has to arrive inside that window. The page
 * posts on its own at `RECOVER_AUTO_AFTER_MS` if the user has not chosen yet. A session that is
 * already gone (404) falls back to the normal recording upload, so the audio is never dropped.
 */
import { describeLiveFailure, LiveApi } from '$lib/api/live';
import { uploadsStore } from '$stores/upload/uploads';

/** Well inside the server's 120 s default, leaving room for the upload itself. */
export const RECOVER_AUTO_AFTER_MS = 60_000;

export type RecoverOutcome =
  | { kind: 'recovered'; fileUuid: string }
  | { kind: 'fallback' }
  | { kind: 'error'; messageKey: string };

const GENERIC = 'live.recover.uploadFailed';

const STATUS_KEYS: Record<number, string> = {
  409: 'live.recover.err.conflict',
  400: 'live.recover.err.notAudio',
  403: 'live.recover.err.serviceToken',
};

export function errorKeyFor(status: number | null): string {
  return (status !== null && STATUS_KEYS[status]) || GENERIC;
}

export async function recoverBackup(sessionUuid: string, backup: Blob): Promise<RecoverOutcome> {
  try {
    const { file_uuid } = await LiveApi.recoverSession(sessionUuid, backup);
    return { kind: 'recovered', fileUuid: file_uuid };
  } catch (error) {
    const { status } = describeLiveFailure(error);
    if (status === 404) {
      uploadsStore.addRecording(backup, 'live-session-backup.webm');
      return { kind: 'fallback' };
    }
    return { kind: 'error', messageKey: errorKeyFor(status) };
  }
}

/** Runs `run` after `RECOVER_AUTO_AFTER_MS`; the returned function cancels it. */
export function armAutoRecover(run: () => void): () => void {
  const timer = setTimeout(run, RECOVER_AUTO_AFTER_MS);
  return () => clearTimeout(timer);
}
