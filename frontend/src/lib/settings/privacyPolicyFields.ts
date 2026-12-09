/**
 * The privacy settings an administrator edits on the Policy and Retention tabs, as a field list.
 *
 * The server owns the values, the bounds and the validation (`/admin/privacy-policy`, 422
 * `out_of_range` and 409 `bound_by_platform` are shown as the server said them); this only says
 * how to draw each key. The three instance switches are not here: `InstancePrivacyCard` is their
 * one editor, because it also owns the purge that follows turning them off. Keys that appear on
 * the Retention tab are not on the Policy tab, so no key has two editors.
 */
import type { LinkedPrivacySettings, PrivacySettings } from '$lib/api/privacy';

type Key = keyof PrivacySettings;

export type PrivacyField =
  | { kind: 'switch'; key: Key; label: string; help: string }
  | { kind: 'number'; key: Key; label: string; help: string; unit: string }
  | {
      kind: 'choice';
      key: Key;
      label: string;
      help: string;
      options: { value: string; label: string }[];
    };

const LAWFUL_BASIS: PrivacyField = {
  kind: 'choice',
  key: 'voiceprint_lawful_basis',
  label: 'privacyData.field.lawfulBasis.label',
  help: 'privacyData.field.lawfulBasis.help',
  options: [
    { value: 'consent', label: 'privacyData.lawfulBasis.consent' },
    { value: 'explicit_consent', label: 'privacyData.lawfulBasis.explicit_consent' },
    { value: 'contract', label: 'privacyData.lawfulBasis.contract' },
    { value: 'legal_obligation', label: 'privacyData.lawfulBasis.legal_obligation' },
    { value: 'legitimate_interests', label: 'privacyData.lawfulBasis.legitimate_interests' },
    { value: 'employment', label: 'privacyData.lawfulBasis.employment' },
    { value: 'other', label: 'privacyData.lawfulBasis.other' },
  ],
};

const NOTICE_OPTIONS = [
  { value: 'voiceprint-upload-statement', label: 'privacyData.notice.voiceprint-upload-statement' },
  { value: 'us-biometric-release', label: 'privacyData.notice.us-biometric-release' },
  { value: 'eu-art9-explicit-consent', label: 'privacyData.notice.eu-art9-explicit-consent' },
];

/** The Policy tab: when consent is required, which notice is shown, how requests and exports run. */
export const POLICY_FIELDS: PrivacyField[] = [
  {
    kind: 'switch',
    key: 'profile_consent_required',
    label: 'privacyData.field.profileConsentRequired.label',
    help: 'privacyData.field.profileConsentRequired.help',
  },
  {
    kind: 'switch',
    key: 'profile_sharing_consent_required',
    label: 'privacyData.field.profileSharingConsentRequired.label',
    help: 'privacyData.field.profileSharingConsentRequired.help',
  },
  LAWFUL_BASIS,
  {
    kind: 'choice',
    key: 'upload_notice_key',
    label: 'privacyData.field.uploadNotice.label',
    help: 'privacyData.field.uploadNotice.help',
    options: NOTICE_OPTIONS,
  },
  {
    kind: 'choice',
    key: 'profile_notice_key',
    label: 'privacyData.field.profileNotice.label',
    help: 'privacyData.field.profileNotice.help',
    options: NOTICE_OPTIONS,
  },
  {
    kind: 'number',
    key: 'dsr_response_days',
    label: 'privacyData.field.dsrResponseDays.label',
    help: 'privacyData.field.dsrResponseDays.help',
    unit: 'privacyData.unit.days',
  },
  {
    kind: 'switch',
    key: 'export_self_service_enabled',
    label: 'privacyData.field.exportSelfService.label',
    help: 'privacyData.field.exportSelfService.help',
  },
];

/** The Retention tab: how long each kind of personal data the privacy layer owns is kept. */
export const RETENTION_FIELDS: PrivacyField[] = [
  {
    kind: 'number',
    key: 'voiceprint_retention_months',
    label: 'privacyData.field.voiceprintRetention.label',
    help: 'privacyData.field.voiceprintRetention.help',
    unit: 'privacyData.unit.months',
  },
  {
    kind: 'number',
    key: 'profile_inactivity_expiry_days',
    label: 'privacyData.field.profileExpiry.label',
    help: 'privacyData.field.profileExpiry.help',
    unit: 'privacyData.unit.days',
  },
  {
    kind: 'choice',
    key: 'profile_expiry_action',
    label: 'privacyData.field.profileExpiryAction.label',
    help: 'privacyData.field.profileExpiryAction.help',
    options: [
      { value: 'erase_voiceprints', label: 'privacyData.expiryAction.erase_voiceprints' },
      { value: 'delete_profile', label: 'privacyData.expiryAction.delete_profile' },
    ],
  },
  {
    kind: 'number',
    key: 'consent_record_retention_days',
    label: 'privacyData.field.consentRecordRetention.label',
    help: 'privacyData.field.consentRecordRetention.help',
    unit: 'privacyData.unit.days',
  },
  {
    kind: 'number',
    key: 'dsr_log_retention_days',
    label: 'privacyData.field.dsrLogRetention.label',
    help: 'privacyData.field.dsrLogRetention.help',
    unit: 'privacyData.unit.days',
  },
  {
    kind: 'number',
    key: 'export_retention_hours',
    label: 'privacyData.field.exportRetention.label',
    help: 'privacyData.field.exportRetention.help',
    unit: 'privacyData.unit.hours',
  },
];

/** The read-only rows: settings another screen edits, with the section that owns each. */
export const LINKED_ROWS: {
  key: keyof LinkedPrivacySettings;
  label: string;
  unit: string | null;
}[] = [
  { key: 'files_retention_enabled', label: 'privacyData.linked.filesRetentionEnabled', unit: null },
  {
    key: 'files_retention_days',
    label: 'privacyData.linked.filesRetentionDays',
    unit: 'privacyData.unit.days',
  },
  {
    key: 'trash_retention_days',
    label: 'privacyData.linked.trashRetentionDays',
    unit: 'privacyData.unit.days',
  },
  {
    key: 'chat_retention_days',
    label: 'privacyData.linked.chatRetentionDays',
    unit: 'privacyData.unit.days',
  },
  {
    key: 'legal_acceptance_retention_days',
    label: 'privacyData.linked.legalAcceptanceRetentionDays',
    unit: 'privacyData.unit.days',
  },
  {
    key: 'audit_log_retention_days',
    label: 'privacyData.linked.auditLogRetentionDays',
    unit: 'privacyData.unit.days',
  },
  { key: 'access_log_enabled', label: 'privacyData.linked.accessLogEnabled', unit: null },
  { key: 'self_erasure_enabled', label: 'privacyData.linked.selfErasureEnabled', unit: null },
  {
    key: 'self_erasure_grace_days',
    label: 'privacyData.linked.selfErasureGraceDays',
    unit: 'privacyData.unit.days',
  },
  {
    key: 'org_erasure_delay_hours',
    label: 'privacyData.linked.orgErasureDelayHours',
    unit: 'privacyData.unit.hours',
  },
  {
    key: 'org_member_erasure_delay_hours',
    label: 'privacyData.linked.orgMemberErasureDelayHours',
    unit: 'privacyData.unit.hours',
  },
  {
    key: 'removed_member_grace_days',
    label: 'privacyData.linked.removedMemberGraceDays',
    unit: 'privacyData.unit.days',
  },
];
