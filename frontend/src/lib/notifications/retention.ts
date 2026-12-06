/**
 * Notification retention (issue #1217).
 *
 * The notification list is an INBOX, not a toast stream: retention is pruned by a
 * pure function at defined moments (app load, on add, panel close), never by a
 * timer and never while the panel is open, so an item cannot vanish under the
 * user's eyes (WCAG 2.2.1).
 *
 * Never auto-removed: errors and warnings, in-flight items, actionable or
 * system-notice types, and unread items younger than {@link UNREAD_RETENTION_MS}.
 */
import type { Notification, NotificationType } from '$stores/websocket';
import { jobKeyOf } from './jobGrouping';
import { taskStateFromStatus } from './runTiming';

export type RetentionClass = 'informational' | 'persistent';

/**
 * Every notification type, classified explicitly. `Record<NotificationType, ...>`
 * makes a new union member a compile error here, and the unit test asserts the
 * runtime key set matches `NOTIFICATION_TYPES`; anything that still slips through
 * (an unknown wire string) is treated as `persistent`, never auto-clearable.
 */
export const RETENTION_BY_TYPE: Record<NotificationType, RetentionClass> = {
  // Outcomes of work the user started; once seen they are history.
  transcription_status: 'informational',
  transcript_ready: 'informational',
  summarization_status: 'informational',
  redaction_status: 'informational',
  topic_extraction_status: 'informational',
  auto_label_status: 'informational',
  youtube_processing_status: 'informational',
  playlist_processing_status: 'informational',
  analytics_status: 'informational',
  audio_extraction_status: 'informational',
  speaker_processing_complete: 'informational',
  clustering_file_complete: 'informational',
  // Pinned by its status while a known task is outstanding ('processing'), and a failure
  // ('error') is kept like any other; only a finished run is clearable.
  post_processing_status: 'informational',
  // Gallery/connection chatter, mostly never shown as a panel row (silent).
  connection_established: 'informational',
  echo: 'informational',
  file_upload: 'informational',
  file_created: 'informational',
  file_updated: 'informational',
  file_deleted: 'informational',
  speaker_updated: 'informational',
  speaker_rename_propagation: 'informational',
  gpu_stats_update: 'informational',
  cache_invalidate: 'informational',
  // In-flight transfer state.
  download_progress: 'persistent',
  // Admin/system notices: the operator may need to find them later.
  // A firing alert the operator must be able to find later (issue #791).
  monitoring_alert: 'persistent',
  reindex_progress: 'persistent',
  reindex_complete: 'persistent',
  reindex_stopped: 'persistent',
  migration_progress: 'persistent',
  migration_complete: 'persistent',
  migration_finalized: 'persistent',
  clustering_progress: 'persistent',
  clustering_complete: 'persistent',
  attribute_migration_progress: 'persistent',
  attribute_migration_complete: 'persistent',
  data_integrity_progress: 'persistent',
  data_integrity_complete: 'persistent',
  embedding_consistency_progress: 'persistent',
  embedding_consistency_complete: 'persistent',
  voiceprint_upgrade_progress: 'persistent',
  voiceprint_upgrade_paused: 'persistent',
  voiceprint_upgrade_complete: 'persistent',
  // Awaiting a user decision or carrying legal/sharing meaning.
  collection_shared: 'persistent',
  collection_share_revoked: 'persistent',
  collection_share_updated: 'persistent',
  collection_access_changed: 'persistent',
  group_member_added: 'persistent',
  group_member_removed: 'persistent',
  file_takedown: 'persistent',
  file_takedown_released: 'persistent',
  // A scheduled data erasure: the admins and the member must be able to find it later.
  erasure_notice: 'persistent',
};

export type RetentionSetting = 'read24h' | 'read7d' | 'never';
export const RETENTION_SETTINGS: readonly RetentionSetting[] = ['read24h', 'read7d', 'never'];
export const DEFAULT_RETENTION: RetentionSetting = 'read24h';

const HOUR_MS = 3_600_000;
const DAY_MS = 24 * HOUR_MS;
/** Read + successful items live this long after being marked read, per setting. */
export const READ_RETENTION_MS: Record<Exclude<RetentionSetting, 'never'>, number> = {
  read24h: 24 * HOUR_MS,
  read7d: 7 * DAY_MS,
};
/** Unread successful items were never seen; keep them long enough to be found. */
export const UNREAD_RETENTION_MS = 14 * DAY_MS;
export const MAX_NOTIFICATIONS = 100;

/**
 * True only for a finished, successful, informational item. Anything in flight,
 * failed, warned, of a persistent class, or of an unknown type is NOT clearable.
 */
export function isAutoClearable(n: Notification): boolean {
  const cls = (RETENTION_BY_TYPE as Record<string, RetentionClass | undefined>)[n.type];
  if (cls !== 'informational') return false;
  // The backend status can be richer than the typed union ('failed',
  // 'not_configured', 'pending', 'done', ...). Only an explicit success counts.
  if (n.status !== undefined && taskStateFromStatus(n.status) !== 'done') return false;
  const wire = n.data?.status;
  if (typeof wire === 'string' && taskStateFromStatus(wire) !== 'done') return false;
  return true;
}

/**
 * A file's processing records render as ONE card, so they are retained as one unit: pruning
 * them one by one would leave a card that says "transcription waiting" for a file whose
 * transcription record merely expired first. Inside a card a skipped task (an LLM task with no
 * provider) is not shown at all, so it must not pin the card forever either.
 */
function unitMemberClearable(n: Notification, inJob: boolean): boolean {
  if (isAutoClearable(n)) return true;
  if (!inJob || RETENTION_BY_TYPE[n.type] !== 'informational') return false;
  return taskStateFromStatus(n.data?.status ?? n.status) === 'skipped';
}

interface Unit {
  members: Notification[];
  prunable: boolean;
  silent: boolean;
  read: boolean;
  newest: number;
}

function unitsOf(list: Notification[]): Unit[] {
  const order: Notification[][] = [];
  const byKey = new Map<string, Notification[]>();
  for (const n of list) {
    const key = jobKeyOf(n);
    const existing = key ? byKey.get(key) : undefined;
    if (existing) {
      existing.push(n);
    } else {
      const members = [n];
      if (key) byKey.set(key, members);
      order.push(members);
    }
  }
  return order.map((members) => {
    const [first] = members;
    const inJob = first !== undefined && jobKeyOf(first) !== null;
    return {
      members,
      prunable: members.every((n) => unitMemberClearable(n, inJob)),
      silent: members.every((n) => n.silent),
      read: members.every((n) => n.read),
      newest: Math.max(...members.map((n) => toMs(n.timestamp))),
    };
  });
}

export interface PruneOptions {
  /** Injected clock (ms since epoch) so the function stays pure and testable. */
  now: number;
  retention: RetentionSetting;
  /** When true nothing is removed: deferred until the panel closes. */
  panelOpen: boolean;
}

export interface PruneResult {
  kept: Notification[];
  /** Visible (non-silent) rows removed, for the "N cleared" note. */
  removedVisible: number;
}

function toMs(d: Date | string | number | undefined): number {
  return d instanceof Date ? d.getTime() : new Date(d ?? Number.NaN).getTime();
}

function expired(n: Notification, opts: PruneOptions): boolean {
  if (opts.retention === 'never') return false;
  if (n.read) {
    const readAt = toMs(n.readAt);
    // No/invalid readAt: the age cannot be proven, so keep it (fail safe).
    return !Number.isNaN(readAt) && opts.now - readAt >= READ_RETENTION_MS[opts.retention];
  }
  const created = toMs(n.timestamp);
  return !Number.isNaN(created) && opts.now - created >= UNREAD_RETENTION_MS;
}

/** Returns the notifications that survive retention. Never mutates the input. */
export function pruneNotifications(list: Notification[], opts: PruneOptions): PruneResult {
  if (opts.panelOpen) return { kept: list, removedVisible: 0 };

  const units = unitsOf(list);
  const dropped = new Set<Unit>();
  for (const u of units) {
    if (u.prunable && u.members.every((n) => expired(n, opts))) dropped.add(u);
  }

  // Hard cap, applied in every mode (it bounds localStorage, it is not time-based), counted
  // in records. Candidate order: invisible (silent) units, then the oldest read
  // informational, then the oldest unread informational. Errors, warnings, in-flight and
  // actionable rows are never candidates, so they may exceed the cap.
  let excess =
    units.filter((u) => !dropped.has(u)).reduce((sum, u) => sum + u.members.length, 0) -
    MAX_NOTIFICATIONS;
  if (excess > 0) {
    const clearable = units.filter((u) => u.prunable && !dropped.has(u));
    const tiers = [
      clearable.filter((u) => u.silent),
      clearable.filter((u) => !u.silent && u.read),
      clearable.filter((u) => !u.silent && !u.read),
    ];
    for (const tier of tiers) {
      // Units are in newest-first order, so reversing gives oldest-first, and the stable
      // sort keeps that order for equal (or unparseable) timestamps.
      const oldestFirst = [...tier].reverse().sort((a, b) => {
        const d = a.newest - b.newest;
        return Number.isNaN(d) ? 0 : d;
      });
      for (const u of oldestFirst) {
        if (excess <= 0) break;
        dropped.add(u);
        excess -= u.members.length;
      }
    }
  }

  if (dropped.size === 0) return { kept: list, removedVisible: 0 };
  const drop = new Set<Notification>();
  let removedVisible = 0;
  for (const u of dropped) {
    u.members.forEach((n) => drop.add(n));
    // A card is one visible item however many records it held.
    if (!u.silent) removedVisible += 1;
  }
  return { kept: list.filter((n) => !drop.has(n)), removedVisible };
}
