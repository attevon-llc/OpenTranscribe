import { describe, it, expect } from 'vitest';
import {
  normalizeTier,
  previewRules,
  type PolicyValues,
  type TierRules,
} from './passwordPolicyTiers';

const strictValues: PolicyValues = {
  password_min_length: 14,
  password_max_length: 0,
  password_require_uppercase: true,
  password_require_lowercase: true,
  password_require_digit: true,
  password_require_special: true,
  password_history_count: 24,
  password_max_age_days: 60,
  password_min_age_hours: 24,
  password_blocklist_enabled: '',
};

describe('normalizeTier', () => {
  it('keeps the four tiers', () => {
    for (const tier of ['basic', 'standard', 'hardened', 'custom']) {
      expect(normalizeTier(tier)).toBe(tier);
    }
  });

  it('maps the earlier names onto their tiers', () => {
    expect(normalizeTier('nist')).toBe('standard');
    expect(normalizeTier(' STIG ')).toBe('hardened');
  });

  it('falls back to hardened, the strictest, for anything else', () => {
    expect(normalizeTier(undefined)).toBe('hardened');
    expect(normalizeTier('paranoid')).toBe('hardened');
  });
});

describe('previewRules', () => {
  const server = (over: Partial<TierRules> = {}): TierRules => ({
    is_preset: false,
    min_length: 12,
    min_length_with_mfa: 12,
    max_length: 0,
    require_uppercase: true,
    require_lowercase: true,
    require_digit: true,
    require_special: true,
    history_count: 24,
    max_age_days: 60,
    min_age_hours: 24,
    blocklist_enabled: false,
    blocklist_default: false,
    ...over,
  });

  it('is null until the server has answered', () => {
    expect(previewRules(undefined, strictValues)).toBeNull();
  });

  it('shows a preset exactly as the server sends it, whatever the form holds', () => {
    const basic = server({ is_preset: true, min_length: 8, min_length_with_mfa: 8 });
    expect(previewRules(basic, strictValues)).toBe(basic);
  });

  it('shows a tier that uses the individual values with the form values, edits included', () => {
    const rules = previewRules(server({ min_length: 12 }), {
      ...strictValues,
      password_min_length: 9,
    });
    expect(rules).toMatchObject({
      min_length: 9,
      min_length_with_mfa: 9,
      require_special: true,
      history_count: 24,
      max_age_days: 60,
      blocklist_enabled: false,
    });
  });

  it('takes the blocklist from the override, or the server default when it is unset', () => {
    const tier = server({ blocklist_default: true });
    expect(previewRules(tier, strictValues)?.blocklist_enabled).toBe(true);
    expect(
      previewRules(tier, { ...strictValues, password_blocklist_enabled: 'false' })
        ?.blocklist_enabled
    ).toBe(false);
    expect(
      previewRules(server(), { ...strictValues, password_blocklist_enabled: 'true' })
        ?.blocklist_enabled
    ).toBe(true);
  });
});
