import { describe, it, expect } from 'vitest';
import { isNoticeOutdated, privacyDataErrorKey } from './privacyDataErrors';

const failure = (code: string) => ({ response: { data: { detail: { code } } } });

describe('privacyDataErrorKey', () => {
  it.each([
    ['preset_diff_changed', 'privacyData.error.presetChanged'],
    ['version_exists', 'privacyData.error.versionExists'],
    ['consent_notice_outdated', 'privacyData.error.noticeOutdated'],
    ['export_disabled', 'privacyData.error.exportDisabled'],
    ['reauth_required', 'privacyData.error.reauthRequired'],
    ['not_open', 'privacyData.error.notOpen'],
  ])('maps %s to its own sentence', (code, key) => {
    expect(privacyDataErrorKey(failure(code), 'privacyData.error.generic')).toBe(key);
  });

  it('falls back for an unknown code, a bare error and a string detail', () => {
    expect(privacyDataErrorKey(failure('brand_new'), 'fb')).toBe('fb');
    expect(privacyDataErrorKey(new Error('x'), 'fb')).toBe('fb');
    expect(privacyDataErrorKey({ response: { data: { detail: 'nope' } } }, 'fb')).toBe('fb');
  });

  it('recognises the stale-notice conflict so a caller can refetch', () => {
    expect(isNoticeOutdated(failure('consent_notice_outdated'))).toBe(true);
    expect(isNoticeOutdated(failure('consent_notice_required'))).toBe(false);
  });
});
