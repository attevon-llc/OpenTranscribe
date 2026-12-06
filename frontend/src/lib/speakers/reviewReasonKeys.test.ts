/**
 * The review reason / action / note key maps cover every value of the generated OpenAPI enum
 * (a value added on the server without copy fails here, not as a raw key in the UI), and every
 * mapped key has a string in every locale.
 */
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  SPEAKER_REVIEW_ACTION_KEYS,
  SPEAKER_REVIEW_NOTE_KEYS,
  SPEAKER_REVIEW_REASON_KEYS,
} from '$lib/i18n/keyMaps';

const spec = JSON.parse(readFileSync(join(process.cwd(), '..', 'backend', 'openapi.json'), 'utf8'));
const enumOf = (name: string): string[] => spec.components.schemas[name].enum;
const localesDir = join(process.cwd(), 'src', 'lib', 'i18n', 'locales');

describe('speakers.review key families', () => {
  it.each([
    ['ReviewReason', SPEAKER_REVIEW_REASON_KEYS, 'speakers.review.reason.'],
    ['ReviewAction', SPEAKER_REVIEW_ACTION_KEYS, 'speakers.review.action.'],
    ['ReviewNote', SPEAKER_REVIEW_NOTE_KEYS, 'speakers.review.note.'],
  ])('%s: the map covers exactly the enum', (name, map, prefix) => {
    expect(Object.keys(map).sort()).toEqual([...enumOf(name)].sort());
    for (const [value, key] of Object.entries(map)) expect(key).toBe(`${prefix}${value}`);
  });

  it.each(readdirSync(localesDir).filter((f) => f.endsWith('.json')))(
    '%s translates every review key',
    (file) => {
      const strings = JSON.parse(readFileSync(join(localesDir, file), 'utf8')) as Record<
        string,
        string
      >;
      const keys = [
        ...Object.values(SPEAKER_REVIEW_REASON_KEYS),
        ...Object.values(SPEAKER_REVIEW_ACTION_KEYS),
        ...Object.values(SPEAKER_REVIEW_NOTE_KEYS),
      ];
      expect(keys.filter((k) => !strings[k]?.trim())).toEqual([]);
    }
  );
});
