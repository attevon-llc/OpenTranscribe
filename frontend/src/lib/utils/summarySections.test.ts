/**
 * `orderedSections` must agree with the Python function the exporter uses. Both read the same
 * fixtures (`backend/tests/fixtures/summary_shapes/*.json`): each holds a `summary` and the
 * `[key, title, known]` triples its sections must come out as.
 */
import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

import { orderedSections } from './summarySections';

// vitest runs from `frontend/`.
const FIXTURES = path.resolve(process.cwd(), '../backend/tests/fixtures/summary_shapes');

interface Shape {
  summary: Record<string, unknown>;
  sections: [string, string, boolean][];
}

const shapes: [string, Shape][] = readdirSync(FIXTURES)
  .filter((name) => name.endsWith('.json'))
  .sort()
  .map((name) => [name, JSON.parse(readFileSync(path.join(FIXTURES, name), 'utf-8')) as Shape]);

describe('orderedSections against the shared shape fixtures', () => {
  it('finds the fixtures (an empty directory would pass vacuously)', () => {
    expect(shapes.length).toBeGreaterThanOrEqual(4);
  });

  it.each(shapes)('%s', (_name, shape) => {
    const got = orderedSections(shape.summary).map((s) => [s.key, s.title, s.known]);
    expect(got).toEqual(shape.sections);
  });
});

describe('orderedSections', () => {
  it('never makes a section of metadata or content_type_detected', () => {
    const keys = orderedSections({
      metadata: { a: 1 },
      content_type_detected: 'meeting',
      bluf: 'x',
    }).map((s) => s.key);
    expect(keys).toEqual(['bluf']);
  });

  it('keeps false and 0 (they are values, not blanks) and drops blank text, [] and {}', () => {
    const keys = orderedSections({ a: false, b: 0, c: '  ', d: [], e: {}, f: null }).map(
      (s) => s.key
    );
    expect(keys).toEqual(['a', 'b']);
  });

  it('Title Cases an unknown key the way Python str.title() does', () => {
    const titles = orderedSections({ one_on_one: 'x', QAPanel: 'y', x2y_z: 'z' }).map(
      (s) => s.title
    );
    expect(titles).toEqual(['One On One', 'Qapanel', 'X2Y Z']);
  });
});
