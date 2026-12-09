import { describe, it, expect } from 'vitest';
import type { LinkedPrivacySettings, PrivacySettings } from '$lib/api/privacy';
import { LINKED_ROWS, POLICY_FIELDS, RETENTION_FIELDS } from './privacyPolicyFields';

// A new key on the contract makes this literal fail to type-check, so a setting can never ship
// with no editor on any tab.
const EDITOR: Record<keyof PrivacySettings, 'instance' | 'policy' | 'retention'> = {
  voiceprint_matching_enabled: 'instance',
  gender_inference_enabled: 'instance',
  voiceprint_upload_consent_required: 'instance',
  profile_consent_required: 'policy',
  profile_sharing_consent_required: 'policy',
  voiceprint_lawful_basis: 'policy',
  upload_notice_key: 'policy',
  profile_notice_key: 'policy',
  voiceprint_retention_months: 'retention',
  profile_inactivity_expiry_days: 'retention',
  profile_expiry_action: 'retention',
  consent_record_retention_days: 'retention',
  dsr_response_days: 'policy',
  dsr_log_retention_days: 'retention',
  export_self_service_enabled: 'policy',
  export_retention_hours: 'retention',
};

const keysOn = (tab: string) =>
  Object.entries(EDITOR)
    .filter(([, t]) => t === tab)
    .map(([k]) => k)
    .sort();

describe('privacy policy fields', () => {
  it('give every setting exactly one editor', () => {
    expect(POLICY_FIELDS.map((f) => f.key).sort()).toEqual(keysOn('policy'));
    expect(RETENTION_FIELDS.map((f) => f.key).sort()).toEqual(keysOn('retention'));
  });

  it('offer every notice and lawful basis the contract names', () => {
    const options = (key: string) =>
      (POLICY_FIELDS.find((f) => f.key === key) as { options: { value: string }[] }).options.map(
        (o) => o.value
      );
    expect(options('upload_notice_key')).toEqual([
      'voiceprint-upload-statement',
      'us-biometric-release',
      'eu-art9-explicit-consent',
    ]);
    expect(options('voiceprint_lawful_basis')).toHaveLength(7);
  });
});

describe('linked rows', () => {
  it('cover every linked setting the contract returns, once', () => {
    const linked: Record<keyof LinkedPrivacySettings, true> = {
      access_log_enabled: true,
      self_erasure_enabled: true,
      self_erasure_grace_days: true,
      org_erasure_delay_hours: true,
      org_member_erasure_delay_hours: true,
      removed_member_grace_days: true,
      files_retention_enabled: true,
      files_retention_days: true,
      trash_retention_days: true,
      chat_retention_days: true,
      legal_acceptance_retention_days: true,
      audit_log_retention_days: true,
    };
    expect(LINKED_ROWS.map((r) => r.key).sort()).toEqual(Object.keys(linked).sort());
  });
});
