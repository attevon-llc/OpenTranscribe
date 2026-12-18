/**
 * XL-4, row 14 of docs/design/repo-hardening/inventory/cross-language.md (F1): the admin queue
 * views show every queue the backend has.
 *
 * `CeleryQueues.ALL` (backend/app/core/queues.py) is the source; `QUEUE_NAME_KEYS` is pinned to it
 * by keyMaps.test.ts. Two components then re-list queues by hand, and a list shorter than the
 * source hides a queue from the admin panel. Each component must spell out either no queue
 * list or every queue. The planted cases run the same check on a changed copy of the source text,
 * so a green run shows the check can fail.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { QUEUE_NAME_KEYS } from './keyMaps';

const srcDir = join(dirname(fileURLToPath(import.meta.url)), '..', '..');

const COMPONENTS = [
  'components/settings/SystemStatisticsPanel.svelte',
  'components/settings/ProcessingDetailsModal.svelte',
];

/** finding id (`<component>`) -> lane that fixes it. A fixed finding fails here until removed. */
const KNOWN_DRIFT: Record<string, string> = {
  'components/settings/SystemStatisticsPanel.svelte': 'FE-9',
  'components/settings/ProcessingDetailsModal.svelte': 'FE-9',
};

const read = (rel: string) => readFileSync(join(srcDir, rel), 'utf8');

/** The queue names of every hand-written list in `source` that names two or more of them. */
function handListedQueues(source: string, all: string[]): string[][] {
  const known = new Set(all);
  const lists: string[][] = [];
  for (const match of source.matchAll(/\[([^\]\n]*['"][^\]\n]*)\]/g)) {
    const names = [...(match[1] ?? '').matchAll(/['"]([a-z][a-z-]*)['"]/g)].map((m) => m[1] ?? '');
    const queues = names.filter((name) => known.has(name));
    if (queues.length >= 2) lists.push(queues);
  }
  return lists;
}

/** Component paths whose hand-written queue list is shorter than `all`. */
function shortLists(sources: Record<string, string>, all: string[]): string[] {
  return Object.entries(sources)
    .filter(([, text]) =>
      handListedQueues(text, all).some((list) => new Set(list).size !== all.length)
    )
    .map(([rel]) => rel);
}

describe('admin queue views list every queue', () => {
  const all = Object.keys(QUEUE_NAME_KEYS);
  const sources = Object.fromEntries(COMPONENTS.map((rel) => [rel, read(rel)]));

  it('reads the queue list', () => {
    expect(all.length).toBeGreaterThanOrEqual(11);
  });

  it('has no hand-written list shorter than QUEUE_NAME_KEYS, except the known ones', () => {
    const found = shortLists(sources, all).sort();
    expect(found).toEqual(Object.keys(KNOWN_DRIFT).sort());
  });

  it('reports a list that leaves a queue out (planted)', () => {
    const planted = { 'x.svelte': `{#each ['gpu', 'download', 'nlp'] as q}` };
    expect(shortLists(planted, all)).toEqual(['x.svelte']);
  });

  it('accepts a list of every queue (control)', () => {
    const full = { 'x.svelte': `{#each [${all.map((q) => `'${q}'`).join(', ')}] as q}` };
    expect(shortLists(full, all)).toEqual([]);
  });
});
