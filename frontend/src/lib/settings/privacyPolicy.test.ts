/**
 * View rules and copy of the privacy controls (issue #1280).
 *
 * The visibility rule is the security-relevant one: the organization panel must stay hidden
 * unless ALL of (managed edition, capability granted, audience org_admin, person is org:admin)
 * hold. The copy checks guard the translation side: a placeholder dropped in one locale prints
 * a raw `{{word}}` or loses the typed confirmation word.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, it, expect } from 'vitest';
import {
  LOCKED_BY_KEYS,
  isLockedAboveOrganization,
  isLockedAboveUser,
  orgPrivacyVisible,
  privacyErrorCode,
  privacyErrorKey,
  purgeCountTotal,
  purgeProtectedTotal,
  purgeStoreTotal,
  purgeVerification,
} from './privacyPolicy';
import { defined } from '$testMocks/defined';

const ALLOWED = {
  isCloudEdition: true,
  capabilityEnabled: true,
  audience: 'org_admin',
  orgRole: 'org:admin',
};

describe('orgPrivacyVisible', () => {
  it('is visible only when every condition holds', () => {
    expect(orgPrivacyVisible(ALLOWED)).toBe(true);
  });

  it.each([
    ['the community edition', { isCloudEdition: false }],
    ['the capability is absent', { capabilityEnabled: false }],
    ['the audience is members, not administrators', { audience: 'member' }],
    ['the audience is unknown', { audience: undefined }],
    ['the person is an organization member', { orgRole: 'org:member' }],
    ['the person has no organization role', { orgRole: undefined }],
  ])('is hidden when %s', (_name, override) => {
    expect(orgPrivacyVisible({ ...ALLOWED, ...override })).toBe(false);
  });
});

describe('lock layers', () => {
  it('an organization cannot override the platform or the deployment, but can its own', () => {
    expect(isLockedAboveOrganization('platform')).toBe(true);
    expect(isLockedAboveOrganization('instance')).toBe(true);
    expect(isLockedAboveOrganization('organization')).toBe(false);
    expect(isLockedAboveOrganization(null)).toBe(false);
  });

  it('a user cannot override any layer above the user', () => {
    expect(
      (['platform', 'instance', 'organization'] as const).every((l) => isLockedAboveUser(l))
    ).toBe(true);
    expect(isLockedAboveUser('user')).toBe(false);
    expect(isLockedAboveUser('consent')).toBe(false);
    expect(isLockedAboveUser(undefined)).toBe(false);
  });
});

describe('error mapping', () => {
  const body = (code: unknown) => ({ response: { data: { detail: { code } } } });

  it('maps the documented codes to their sentence and anything else to the fallback', () => {
    expect(privacyErrorKey(body('policy_still_enabled'), 'x')).toBe('privacy.error.stillEnabled');
    expect(privacyErrorKey(body('policy_locked'), 'x')).toBe('privacy.error.policyLocked');
    expect(privacyErrorKey(body('purge_scope_not_allowed'), 'x')).toBe(
      'privacy.error.scopeNotAllowed'
    );
    expect(privacyErrorKey(body('something_new'), 'fallback.key')).toBe('fallback.key');
    expect(privacyErrorKey(new Error('boom'), 'fallback.key')).toBe('fallback.key');
  });

  it('reads a code only when detail is an object carrying a string code', () => {
    expect(privacyErrorCode({ response: { data: { detail: 'plain text' } } })).toBeUndefined();
    expect(privacyErrorCode(body(42))).toBeUndefined();
    expect(privacyErrorCode(body('policy_locked'))).toBe('policy_locked');
  });

  it('sums purge counts per store and overall, and ignores a missing report', () => {
    const counts = { postgres: { speakers: 3, profiles: 2 }, opensearch: { docs: 4 } };
    expect(purgeStoreTotal(counts, 'postgres')).toBe(5);
    expect(purgeStoreTotal(counts, 'opensearch')).toBe(4);
    expect(purgeStoreTotal(counts, 'elsewhere')).toBe(0);
    expect(purgeCountTotal(counts)).toBe(9);
    expect(purgeCountTotal(null)).toBe(0);
    expect(purgeStoreTotal(undefined, 'postgres')).toBe(0);
  });

  describe('protected (kept) recordings', () => {
    it('counts held and quarantined files, and is 0 when absent, null or zero', () => {
      expect(purgeProtectedTotal(null)).toBe(0);
      expect(purgeProtectedTotal(undefined)).toBe(0);
      expect(purgeProtectedTotal({ postgres: { speakers: 5 } })).toBe(0);
      expect(
        purgeProtectedTotal({ postgres: { files_skipped_held: 0, files_skipped_quarantined: 0 } })
      ).toBe(0);
      expect(
        purgeProtectedTotal({
          postgres: { files_skipped_held: 2, files_skipped_quarantined: 1, profiles_retained: 9 },
        })
      ).toBe(3);
    });

    it('does not count the skip counters as deletions', () => {
      const counts = { postgres: { speakers: 4, files_skipped_held: 2, profiles_retained: 1 } };
      expect(purgeStoreTotal(counts, 'postgres')).toBe(4);
      expect(purgeCountTotal(counts)).toBe(4);
    });

    it('is verified-except-protected only when something was kept', () => {
      const base = { residual: { a: 0 }, residual_ok: true, residual_unverified: [] as string[] };
      expect(
        purgeVerification({ ...base, counts: { postgres: { profiles_retained: 1 } } })
      ).toEqual({
        state: 'verified_except_protected',
      });
      expect(
        purgeVerification({ ...base, counts: { postgres: { files_skipped_held: 0 } } })
      ).toEqual({
        state: 'verified',
      });
      // Something left over still wins and is reported as such.
      expect(
        purgeVerification({
          ...base,
          residual: { a: 2 },
          residual_ok: false,
          counts: { postgres: { files_skipped_held: 3 } },
        })
      ).toEqual({ state: 'remaining', remaining: 2 });
    });
  });

  describe('purgeVerification', () => {
    const base = {
      residual: { a: 0, b: 0 },
      residual_ok: true,
      residual_unverified: [] as string[],
    };

    it('is verified only when everything was measured and is zero', () => {
      expect(purgeVerification(base)).toEqual({ state: 'verified' });
    });

    it('reports what remains, and that outranks "could not check"', () => {
      const left = { ...base, residual: { a: 1, b: 2 }, residual_ok: false };
      expect(purgeVerification(left)).toEqual({ state: 'remaining', remaining: 3 });
      expect(purgeVerification({ ...left, residual_unverified: ['c'] })).toEqual({
        state: 'remaining',
        remaining: 3,
      });
    });

    it('never reads an unmeasured store as clean', () => {
      expect(
        purgeVerification({ ...base, residual_ok: false, residual_unverified: ['c', 'd'] })
      ).toEqual({ state: 'unverified', unverified: 2 });
    });

    it('has no verdict before a pass has measured anything', () => {
      expect(
        purgeVerification({ residual: null, residual_ok: null, residual_unverified: [] })
      ).toEqual({ state: 'unknown' });
    });

    it('does not trust residual_ok on its own: a zero residual with the flag off is unknown', () => {
      expect(purgeVerification({ ...base, residual_ok: false })).toEqual({ state: 'unknown' });
    });
  });
});

describe('privacy.* copy in every locale', () => {
  const dir = join(__dirname, '..', 'i18n', 'locales');
  const files = readdirSync(dir).filter((f) => f.endsWith('.json'));
  const load = (f: string) =>
    JSON.parse(readFileSync(join(dir, f), 'utf8')) as Record<string, string>;
  const en = load('en.json');
  const keys = Object.keys(en).filter((k) => k.startsWith('privacy.'));
  // A plural base carries each locale's own CLDR forms (ja: other only), so compare the form a
  // locale actually has against English's `_other`.
  const enFor = (k: string, loc: Record<string, string>) =>
    defined(k in loc ? en[k] : en[k.replace(/_(zero|one|two|few|many)$/, '_other')] ?? en[k]);
  const placeholders = (s: string) =>
    [...s.matchAll(/\{\{(\w+)\}\}/g)].map((m) => defined(m[1])).sort();

  it('has the keys the code maps to', () => {
    const mapped = [
      ...Object.values(LOCKED_BY_KEYS),
      'privacy.error.policyLocked',
      'privacy.error.stillEnabled',
      'privacy.error.scopeNotAllowed',
    ];
    expect(keys.length).toBeGreaterThan(60);
    for (const key of mapped) expect(en[key], key).toBeTruthy();
  });

  it.each(files.filter((f) => f !== 'en.json'))(
    '%s is translated, keeps every placeholder and never has an empty string',
    (file) => {
      const locale = load(file);
      const present = keys.filter((k) => k in locale);
      const sameAsEnglish = present.filter((k) => locale[k] === en[k]);
      expect(sameAsEnglish).toEqual([]);
      const broken = present.filter(
        (k) =>
          !locale[k]?.trim() ||
          placeholders(defined(locale[k])).join() !== placeholders(enFor(k, locale)).join()
      );
      expect(broken).toEqual([]);
    }
  );
});
