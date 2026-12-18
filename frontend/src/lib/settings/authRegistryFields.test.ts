import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';

// Every registry key an admin can edit on an Authentication page has a form field there.
// The registry is Python (the one source); this reads its entries rather than copying them.
const ROOT = resolve(__dirname, '../../../..');
const REGISTRY = resolve(ROOT, 'backend/app/services/system/settings_registry.py');
const PAGES = resolve(__dirname, '../../components/settings');

const OWNED = [
  'AuthenticationSettings',
  'LDAPSettings',
  'OIDCSettings',
  'SAMLSettings',
  'PKISettings',
  'ProxySettings',
  'SessionSettings',
  'LocalAuthSettings',
  'PasswordPolicySettings',
  'SecuritySettings',
  'AuthMailDesignation',
  'EmailConfigModal',
  'AccountStatusDashboard',
];

// The registry lists these but the backend's category schemas do not accept them, so no form can
// save them yet. Needs a backend change (a field on PasswordPolicyConfig); listed, not hidden.
const NO_BACKEND_FIELD = new Set(['password_context_words']);

// A mail key is a column of the designated config row; the form names the field without the prefix.
const formName = (key: string) => key.replace(/^encrypted_/, '');

function authEntries(): { env: string; key: string; page: string }[] {
  const src = readFileSync(REGISTRY, 'utf8');
  const re = /\(\s*"([A-Z0-9_]+)",\s*"([a-z0-9_]+)",\s*"(authentication\/[a-z-]+)"/g;
  return [...src.matchAll(re)].map((m) => ({ env: m[1] ?? '', key: m[2] ?? '', page: m[3] ?? '' }));
}

function fieldSource(): string {
  const files = readdirSync(PAGES).filter(
    (f) => f.endsWith('.svelte') && OWNED.includes(f.replace('.svelte', ''))
  );
  const extra = [
    resolve(__dirname, 'authFormDefaults.ts'),
    resolve(__dirname, 'emailConfigPayload.ts'),
  ];
  return [...files.map((f) => resolve(PAGES, f)), ...extra]
    .map((p) => readFileSync(p, 'utf8'))
    .join('\n');
}

describe('registry keys on Authentication pages', () => {
  const entries = authEntries();

  it('reads the registry (a broken parser must not pass the check below)', () => {
    expect(entries.length).toBeGreaterThan(100);
  });

  it('every key has a form field on its page', () => {
    const src = fieldSource();
    const missing = entries
      .filter((e) => !NO_BACKEND_FIELD.has(e.key) && !src.includes(formName(e.key)))
      .map((e) => `${e.page}: ${e.key}`);
    expect(missing).toEqual([]);
  });
});
