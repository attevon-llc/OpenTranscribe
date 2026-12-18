/**
 * The interface-language name of a file or task status. The API's `display_status` is English
 * text ("Completed"); the status code beside it is stable, so the label is chosen from the code.
 */
import type { Translate } from '$lib/i18n';

const STATUS_KEYS: Record<string, string> = {
  completed: 'common.completed',
  processing: 'common.processing',
  pending: 'common.pending',
  error: 'common.error',
  failed: 'fileStatus.failed',
  in_progress: 'fileStatus.inProgress',
  waiting: 'fileStatus.waiting',
  cancelling: 'common.cancelling',
  cancelled: 'common.cancelled',
  orphaned: 'common.orphaned',
  success: 'common.success',
  // Task states the backend writes (core/constants.py TASK_STATUS_*) and the Celery states a
  // task can surface.
  skipped: 'notifications.job.state.skipped',
  canceled: 'common.cancelled',
  revoked: 'common.cancelled',
};

/** Translated status, or `fallback` (the server's text) for a status with no key. */
export function translateFileStatus(
  t: Translate,
  status: string | null | undefined,
  fallback = ''
): string {
  const key = status ? STATUS_KEYS[status.toLowerCase().replace(/ /g, '_')] : undefined;
  return key ? t(key) : fallback || status || '';
}

/** A status code as readable words: `some_state` becomes "Some State". */
const titleCased = (status: string) =>
  status.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

/**
 * The label of a background task's status in an admin table: translated when the code is known,
 * else the code as readable words (never a raw `snake_case` code).
 */
export function taskStatusLabel(t: Translate, status: string | null | undefined): string {
  return translateFileStatus(t, status, titleCased(status ?? ''));
}
