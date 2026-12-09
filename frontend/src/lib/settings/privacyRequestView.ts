/**
 * Labels for the data-subject-request words the server returns. The server owns the statuses,
 * outcomes and deadlines; this only maps each word to a literal translation key.
 */
import type { DsrKind, DsrOut, DsrStatus } from '$lib/api/privacyRights';

export const DSR_KINDS: { kind: DsrKind; label: string }[] = [
  { kind: 'access', label: 'privacyData.requests.kinds.access' },
  { kind: 'export', label: 'privacyData.requests.kinds.export' },
  { kind: 'erasure', label: 'privacyData.requests.kinds.erasure' },
  { kind: 'rectification', label: 'privacyData.requests.kinds.rectification' },
  { kind: 'restriction', label: 'privacyData.requests.kinds.restriction' },
  { kind: 'objection', label: 'privacyData.requests.kinds.objection' },
];

export const KIND_KEY: Record<DsrKind, string> = Object.fromEntries(
  DSR_KINDS.map((k) => [k.kind, k.label])
) as Record<DsrKind, string>;

export const STATUS_KEY: Record<DsrStatus, string> = {
  received: 'privacyData.requests.status.received',
  in_progress: 'privacyData.requests.status.in_progress',
  completed: 'privacyData.requests.status.completed',
  rejected: 'privacyData.requests.status.rejected',
  cancelled: 'privacyData.requests.status.cancelled',
};

export const OUTCOME_KEY: Record<NonNullable<DsrOut['outcome']>, string> = {
  fulfilled: 'privacyData.requests.outcome.fulfilled',
  partially_fulfilled: 'privacyData.requests.outcome.partially_fulfilled',
  refused_identity: 'privacyData.requests.outcome.refused_identity',
  refused_exemption: 'privacyData.requests.outcome.refused_exemption',
  withdrawn_by_subject: 'privacyData.requests.outcome.withdrawn_by_subject',
  no_data: 'privacyData.requests.outcome.no_data',
};

/** The outcomes an administrator may close a request with (`withdrawn_by_subject` is the person's). */
export const CLOSE_OUTCOMES: NonNullable<DsrOut['outcome']>[] = [
  'fulfilled',
  'partially_fulfilled',
  'refused_identity',
  'refused_exemption',
  'no_data',
];

export const STATUS_VARIANT: Record<
  DsrStatus,
  'default' | 'info' | 'success' | 'warning' | 'error'
> = {
  received: 'info',
  in_progress: 'info',
  completed: 'success',
  rejected: 'warning',
  cancelled: 'default',
};
