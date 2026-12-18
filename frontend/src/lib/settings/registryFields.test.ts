import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';

// Every registry setting has a form field on the admin page that owns it, in every area.
// The registry is Python (the one source); this reads its entries rather than copying them.
const ROOT = resolve(__dirname, '../../../..');
const REGISTRY = resolve(ROOT, 'backend/app/services/system/settings_registry.py');
const PAGES = resolve(__dirname, '../../components/settings');

const AUTH_PAGES = [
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
];

// Where each non-authentication area is edited. Search and YouTube policy have their own panel;
// a page lists the registry names it edits (RegistryFields) or the page slug it reports on
// (RegistryEnvNote, for LLM and ASR provider names that have no stored row).
const AREA_PAGES: Record<string, string[]> = {
  users: ['AccountStatusDashboard'],
  llm: ['LLMSettings'],
  'asr-providers': ['asr/AsrCloudProviders'],
  search: ['SearchSettings'],
  'task-health': ['AdminTaskHealthPanel'],
  legal: ['LegalSettings'],
  'audit-log': ['AuditLogViewer'],
  cache: ['CacheSettings'],
};

// The cache page predates the registry: its field saves the same system setting through its own
// route and is named `retention_days`.
const OWN_FIELD: Record<string, string> = { DERIVED_CACHE_RETENTION_DAYS: 'retention_days' };

// The registry lists these but the backend's category schemas do not accept them, so no form can
// save them yet. Needs a backend change (a field on PasswordPolicyConfig); listed, not hidden.
const NO_BACKEND_FIELD = new Set(['password_context_words']);

// A mail key is a column of the designated config row; the form names the field without the prefix.
const formName = (key: string) => key.replace(/^encrypted_/, '');

type Entry = { env: string; key: string | null; page: string; area: string };

function entries(): Entry[] {
  const src = readFileSync(REGISTRY, 'utf8');
  const re = /\(\s*"([A-Z0-9_]+)",\s*(?:"([a-z0-9_.]+)"|None),\s*"([a-z0-9/-]+)"/g;
  return [...src.matchAll(re)].map((m) => ({
    env: m[1] ?? '',
    key: m[2] ?? null,
    page: m[3] ?? '',
    area: (m[3] ?? '').split('/')[0] ?? '',
  }));
}

const read = (path: string) => readFileSync(path, 'utf8');
const pageSource = (names: string[]) =>
  names.map((n) => read(resolve(PAGES, `${n}.svelte`))).join('\n');

function authSource(): string {
  const files = readdirSync(PAGES).filter(
    (f) => f.endsWith('.svelte') && AUTH_PAGES.includes(f.replace('.svelte', ''))
  );
  const extra = [
    resolve(__dirname, 'authFormDefaults.ts'),
    resolve(__dirname, 'emailConfigPayload.ts'),
  ];
  return [...files.map((f) => resolve(PAGES, f)), ...extra].map(read).join('\n');
}

// Does the area's page carry a field (or, for a name with no stored row, the source note) for it?
function hasField(e: Entry, src: string): boolean {
  // A key with a dot is a system setting, which a RegistryFields panel names by its variable.
  if (e.area === 'authentication' && !e.key?.includes('.')) {
    return NO_BACKEND_FIELD.has(e.key ?? '') || src.includes(formName(e.key ?? ''));
  }
  if (e.key === null) return src.includes(`page="${e.page}"`);
  return src.includes(OWN_FIELD[e.env] ?? e.env);
}

describe('registry settings have a form field on their page', () => {
  const all = entries();

  it('reads the registry (a broken parser must not pass the checks below)', () => {
    expect(all.length).toBeGreaterThan(190);
  });

  it('every area has pages that own it', () => {
    const areas = new Set(all.map((e) => e.area));
    areas.delete('authentication');
    expect([...areas].sort()).toEqual(Object.keys(AREA_PAGES).sort());
  });

  it('every authentication key has a form field on its page', () => {
    const src = authSource();
    const missing = all
      .filter((e) => e.area === 'authentication' && !hasField(e, src))
      .map((e) => `${e.page}: ${e.key}`);
    expect(missing).toEqual([]);
  });

  for (const [area, pages] of Object.entries(AREA_PAGES)) {
    it(`every ${area} setting has a field or source note on its page`, () => {
      const src = pageSource(pages);
      const missing = all.filter((e) => e.area === area && !hasField(e, src)).map((e) => e.env);
      expect(missing).toEqual([]);
    });
  }
});
