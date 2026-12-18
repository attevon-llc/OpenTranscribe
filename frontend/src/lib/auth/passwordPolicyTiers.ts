/**
 * The password-policy tiers an admin can pick, and how the panel previews one.
 *
 * The rules of each tier come from the server (`GET /admin/auth-config/password-policy/tiers`,
 * `auth.password_policy.tier_rules`); this module holds no copy of them. A preset tier shows
 * the server's rules; `hardened` and `custom` enforce the individual values exactly as set, so
 * the preview reads those from the form, which is how an unsaved edit shows at once.
 */
import type { components } from '$lib/api/generated/openapi';

export const PASSWORD_TIERS = ['basic', 'standard', 'hardened', 'custom'] as const;
export type PasswordTier = (typeof PASSWORD_TIERS)[number];

export type TierRules = components['schemas']['PasswordTierRules'];
export type TierPresets = Partial<Record<PasswordTier, TierRules>>;

/** `nist` and `stig` are the earlier spellings of `standard` and `hardened`. */
export function normalizeTier(value: unknown): PasswordTier {
  const name = String(value ?? '')
    .trim()
    .toLowerCase();
  if (name === 'nist') return 'standard';
  if (name === 'stig') return 'hardened';
  return (PASSWORD_TIERS as readonly string[]).includes(name) ? (name as PasswordTier) : 'hardened';
}

/** The individual values stored for the policy (what `custom` and `hardened` use). */
export interface PolicyValues {
  password_min_length: number;
  password_max_length: number;
  password_require_uppercase: boolean;
  password_require_lowercase: boolean;
  password_require_digit: boolean;
  password_require_special: boolean;
  password_history_count: number;
  password_max_age_days: number;
  password_min_age_hours: number;
  /** '' = the tier's default, otherwise 'true' / 'false'. */
  password_blocklist_enabled: string;
}

/** The password fields the policy panel edits on the Local tab's form object. */
export interface PasswordPolicyFormData extends PolicyValues {
  password_policy_profile: string;
  password_hibp_enabled: boolean;
  password_policy_enabled: boolean;
}

/**
 * What the panel previews for `tier`: the server's rules for a preset, the form's values for
 * a tier that uses them. `null` until the server's answer is in.
 */
export function previewRules(
  server: TierRules | undefined,
  values: PolicyValues
): TierRules | null {
  if (!server) return null;
  if (server.is_preset) return server;
  const override = values.password_blocklist_enabled;
  const minLength = Number(values.password_min_length) || 0;
  return {
    ...server,
    min_length: minLength,
    min_length_with_mfa: minLength,
    max_length: Number(values.password_max_length) || 0,
    require_uppercase: values.password_require_uppercase,
    require_lowercase: values.password_require_lowercase,
    require_digit: values.password_require_digit,
    require_special: values.password_require_special,
    history_count: values.password_history_count,
    max_age_days: values.password_max_age_days,
    min_age_hours: values.password_min_age_hours,
    blocklist_enabled: override ? override === 'true' : server.blocklist_default,
  };
}
