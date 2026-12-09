/**
 * The sentence for each error code the privacy-rights routes return (`detail.code`). Keys are
 * literals, never built from the code, so the unused-key check and the bundler can see them.
 */
import { privacyErrorCode } from '$lib/settings/privacyPolicy';

const KEYS: Record<string, string> = {
  bound_by_platform: 'privacyData.error.boundByPlatform',
  out_of_range: 'privacyData.error.outOfRange',
  invalid_type: 'privacyData.error.invalidValue',
  invalid_choice: 'privacyData.error.invalidValue',
  conflicting_values: 'privacyData.error.invalidValue',
  preset_diff_changed: 'privacyData.error.presetChanged',
  preset_not_found: 'privacyData.error.presetNotFound',
  version_exists: 'privacyData.error.versionExists',
  invalid_notice: 'privacyData.error.invalidNotice',
  consent_notice_outdated: 'privacyData.error.noticeOutdated',
  consent_notice_required: 'privacyData.error.noticeRequired',
  profile_restricted: 'privacyData.error.profileRestricted',
  export_disabled: 'privacyData.error.exportDisabled',
  export_not_ready: 'privacyData.error.exportNotReady',
  not_open: 'privacyData.error.notOpen',
  already_extended: 'privacyData.error.alreadyExtended',
  link_mismatch: 'privacyData.error.linkMismatch',
  reauth_required: 'privacyData.error.reauthRequired',
  request_exists: 'privacyData.error.requestExists',
  last_super_admin: 'privacyData.error.lastSuperAdmin',
  ledger_unavailable: 'privacyData.error.unavailable',
  subject_required: 'privacyData.error.subjectRequired',
  note_required: 'privacyData.error.noteRequired',
  reason_required: 'privacyData.error.noteRequired',
  extension_too_long: 'privacyData.error.extensionInvalid',
  extension_not_later: 'privacyData.error.extensionInvalid',
  received_at_out_of_range: 'privacyData.error.receivedInvalid',
};

/** True for the 409 that means "the notice changed while you were looking: fetch it again". */
export function isNoticeOutdated(error: unknown): boolean {
  return privacyErrorCode(error) === 'consent_notice_outdated';
}

/** The translated-key for an error, or the caller's generic key when the code is unknown. */
export function privacyDataErrorKey(error: unknown, fallbackKey: string): string {
  const code = privacyErrorCode(error);
  return (code && KEYS[code]) || fallbackKey;
}
