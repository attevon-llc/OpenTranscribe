/**
 * #970 guard: i18n keys must be literals.
 *
 * `$t(`x.${value}`)` renders the raw dotted key whenever `value` has no string, and
 * nothing else in the repo notices (`check:i18n` checks locale parity, `svelte-check`
 * sees a string). Two checks close it: (1) no source file builds a `t(...)` key by
 * interpolation or concatenation, (2) every literal key in `keyMaps.ts` exists,
 * non-empty, in every locale.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import * as keyMaps from './keyMaps';
import * as pipelineKeys from '$lib/settings/pipelineKeys';
import * as auditEventKeys from './auditEventKeys';
import { ORG_AUDIT_EVENT_KEYS } from './auditEventKeys';
import { keyFor, labelFor } from './keyMaps';

const here = dirname(fileURLToPath(import.meta.url));
const srcDir = join(here, '..', '..');
const localesDir = join(here, 'locales');

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) return name === 'node_modules' ? [] : walk(full);
    return /\.(svelte|ts)$/.test(name) && !/\.test\.ts$/.test(name) ? [full] : [];
  });
}

// `t(` preceded by a non-word char or `$`; first argument is a template literal with
// `${` or a string literal followed by `+`.
const DYNAMIC_KEY = /(?<![\w])t\(\s*(`[^`]*\$\{|'[^']*'\s*\+|"[^"]*"\s*\+)/;

describe('no dynamically built i18n keys', () => {
  it('scans a realistic number of files', () => {
    expect(walk(srcDir).length).toBeGreaterThan(200);
  });

  it('the detector matches the constructs it exists to catch', () => {
    expect(DYNAMIC_KEY.test('{$t(`a.b.${x}`)}')).toBe(true);
    expect(DYNAMIC_KEY.test("i18next.t('a.' + x)")).toBe(true);
    expect(DYNAMIC_KEY.test("$t('a.b')")).toBe(false);
    expect(DYNAMIC_KEY.test('$t(`a.b`)')).toBe(false);
  });

  it('no source file calls t() with an interpolated or concatenated key', () => {
    const offenders: string[] = [];
    for (const file of walk(srcDir)) {
      readFileSync(file, 'utf8')
        .split('\n')
        .forEach((line, i) => {
          if (DYNAMIC_KEY.test(line)) offenders.push(`${relative(srcDir, file)}:${i + 1}`);
        });
    }
    expect(offenders).toEqual([]);
  });
});

const mapKeys = [
  ...Object.values(keyMaps),
  ...Object.values(pipelineKeys),
  ...Object.values(auditEventKeys),
]
  .filter((v): v is Record<string, string> => typeof v === 'object' && v !== null)
  .flatMap((m) => Object.values(m));

describe('keyMaps.ts keys resolve in every locale', () => {
  const locales = readdirSync(localesDir).filter((f) => f.endsWith('.json'));

  it('finds the locales and a non-trivial number of mapped keys', () => {
    expect(locales).toHaveLength(12);
    expect(mapKeys.length).toBeGreaterThan(50);
  });

  it.each(locales)('%s has a non-empty string for every mapped key', (file) => {
    const strings = JSON.parse(readFileSync(join(localesDir, file), 'utf8')) as Record<
      string,
      string
    >;
    const missing = mapKeys.filter((k) => typeof strings[k] !== 'string' || !strings[k].trim());
    expect(missing).toEqual([]);
  });
});

describe('keyFor / labelFor', () => {
  const map = { a: 'x.a' };
  const t = (k: string) => `T(${k})`;

  it('maps known values and falls back for unknown, null and prototype keys', () => {
    expect(keyFor(map, 'a', 'fb')).toBe('x.a');
    expect(keyFor(map, 'zzz', 'fb')).toBe('fb');
    expect(keyFor(map, null, 'fb')).toBe('fb');
    expect(keyFor(map, 'toString', 'fb')).toBe('fb');
  });

  it('labelFor shows the raw value, never a key, when unmapped', () => {
    expect(labelFor(t, map, 'a')).toBe('T(x.a)');
    expect(labelFor(t, map, 'new_engine')).toBe('new_engine');
    expect(labelFor(t, map, undefined)).toBe('');
  });
});

describe('ORG_AUDIT_EVENT_KEYS: owner change (#1105)', () => {
  it('labels the organization owner change', () => {
    expect(ORG_AUDIT_EVENT_KEYS['org.owner.change']).toBe('orgAudit.event.ownerChange');
    expect(ORG_AUDIT_EVENT_KEYS['org.content.transfer']).toBe('orgAudit.event.contentTransfer');
  });
});

describe('ORG_AUDIT_EVENT_KEYS: scheduled erasure events (#1105)', () => {
  it('labels the three scheduled-erasure events an organization admin now reads', () => {
    expect(ORG_AUDIT_EVENT_KEYS['gdpr.erasure.scheduled']).toBe('orgAudit.event.erasureScheduled');
    expect(ORG_AUDIT_EVENT_KEYS['gdpr.erasure.cancelled']).toBe('orgAudit.event.erasureCancelled');
    expect(ORG_AUDIT_EVENT_KEYS['gdpr.erasure.execution_started']).toBe(
      'orgAudit.event.erasureStarted'
    );
  });
});

describe('ORG_AUDIT_EVENT_KEYS: legal-hold freeze events (v0.7.0)', () => {
  it('labels a comment on a held file, and keeps the historic transcript-edit label', () => {
    expect(ORG_AUDIT_EVENT_KEYS['content.hold.annotation']).toBe('orgAudit.event.holdAnnotation');
    // No longer emitted (a held file now refuses edits), but rows already in the log must
    // still read as words, not as a raw identifier.
    expect(ORG_AUDIT_EVENT_KEYS['content.transcript.edit']).toBe(
      'orgAudit.event.transcriptEditedHeld'
    );
  });
});

describe('ORG_AUDIT_EVENT_KEYS: privacy and data rights events (#1132)', () => {
  const EVENTS: Record<string, string> = {
    'privacy.consent.grant': 'orgAudit.event.consentGranted',
    'privacy.consent.withdraw': 'orgAudit.event.consentWithdrawn',
    'privacy.profile.restrict': 'orgAudit.event.profileRestricted',
    'privacy.notice.change': 'orgAudit.event.noticeChanged',
    'privacy.preset.apply': 'orgAudit.event.presetApplied',
    'privacy.export.requested': 'orgAudit.event.exportRequested',
    'privacy.export.completed': 'orgAudit.event.exportCompleted',
    'privacy.export.downloaded': 'orgAudit.event.exportDownloaded',
    'privacy.dsr.received': 'orgAudit.event.requestReceived',
    'privacy.dsr.status_change': 'orgAudit.event.requestStatusChanged',
    'speaker_profile.delete': 'orgAudit.event.profileDeleted',
    'content.speaker_profile.view': 'orgAudit.event.profileViewed',
  };

  it('labels every event the privacy layer writes, by its wire identifier', () => {
    for (const [event, key] of Object.entries(EVENTS)) {
      expect(ORG_AUDIT_EVENT_KEYS[event], event).toBe(key);
    }
  });
});

describe('QUEUE_NAME_KEYS covers the backend queue list', () => {
  // The source of truth is `CeleryQueues.ALL` (backend/app/core/queues.py). A queue with no
  // key falls back to its raw name ("voiceprint-upgrade") in every language.
  const queuesPy = readFileSync(
    join(srcDir, '..', '..', 'backend', 'app', 'core', 'queues.py'),
    'utf8'
  );
  const classBody = queuesPy.slice(queuesPy.indexOf('class CeleryQueues'));
  const constants = new Map(
    [...classBody.matchAll(/^ {4}([A-Z_]+) = "([^"]+)"/gm)].map((m) => [m[1], m[2]] as const)
  );
  const all = (/ALL: list\[str\] = \[([^\]]*)\]/.exec(classBody)?.[1] ?? '')
    .split(',')
    .map((name) => name.trim())
    .filter(Boolean)
    .map((name) => constants.get(name));

  it('reads the backend list', () => {
    expect(all.length).toBeGreaterThanOrEqual(11);
    expect(all).not.toContain(undefined);
    expect(all).toContain('gpu');
  });

  it('has a label key for every queue, and none for a queue that does not exist', () => {
    expect(Object.keys(keyMaps.QUEUE_NAME_KEYS).sort()).toEqual([...all].sort());
  });
});
