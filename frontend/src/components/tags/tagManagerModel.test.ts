import { describe, it, expect } from 'vitest';
import type { TagCollisionCluster } from '$lib/types/tag';
import type { TagListEntry } from './TagList.svelte';
import {
  buildEntryIndex,
  reduceSelection,
  suggestedSurvivor,
  visibleTags,
} from './tagManagerModel';

function entry(uuid: string, name: string, usage_count = 1): TagListEntry {
  return { uuid, name, source: 'manual', usage_count, can_write: true, ownership: 'mine' };
}

const cluster = (
  members: string[],
  suggestions: string[],
  survivor: string | null
): TagCollisionCluster => ({
  normalized_name: 'c',
  members: members.map((uuid) => ({ ...entry(uuid, uuid), suggested_survivor: uuid === survivor })),
  suggested_survivor_uuid: survivor,
  suggestions: suggestions.map((uuid) => ({ ...entry(uuid, uuid), similarity: 0.9 })),
});

describe('buildEntryIndex', () => {
  it('lists rows, then members, then suggestions, first occurrence only', () => {
    const index = buildEntryIndex(
      [entry('a', 'A')],
      [cluster(['a', 'b'], ['c', 'b'], null), cluster(['d'], ['c'], null)]
    );
    expect(index.map((tag) => tag.uuid)).toEqual(['a', 'b', 'c', 'd']);
  });

  it('keeps only the fields the panels use', () => {
    const [tag] = buildEntryIndex([{ ...entry('a', 'A'), extra: 1 } as TagListEntry], []);
    expect(Object.keys(tag ?? {}).sort()).toEqual(
      ['can_write', 'name', 'ownership', 'source', 'usage_count', 'uuid'].sort()
    );
  });
});

describe('visibleTags', () => {
  const rows = [entry('1', 'Zebra'), entry('2', 'apple'), entry('3', 'Mango')];

  it('matches a trimmed, lower-cased substring and keeps server order for usage', () => {
    expect(visibleTags(rows, '  A ', 'usage').map((tag) => tag.name)).toEqual([
      'Zebra',
      'apple',
      'Mango',
    ]);
    expect(visibleTags(rows, 'ZEB', 'usage').map((tag) => tag.name)).toEqual(['Zebra']);
  });

  it('sorts a copy by name without touching the input', () => {
    expect(visibleTags(rows, '', 'name').map((tag) => tag.name)).toEqual([
      'apple',
      'Mango',
      'Zebra',
    ]);
    expect(rows.map((tag) => tag.name)).toEqual(['Zebra', 'apple', 'Mango']);
  });

  it('treats whitespace as no query', () => {
    expect(visibleTags(rows, '   ', 'usage')).toHaveLength(3);
  });
});

describe('reduceSelection', () => {
  it.each([
    ['replace', ['a'], ['b', 'c'], ['b', 'c']],
    ['range', ['a'], ['b', 'c'], ['b', 'c']],
    ['add', ['a', 'b'], ['b', 'c'], ['a', 'b', 'c']],
    ['toggle', ['a', 'b'], ['b', 'c'], ['a', 'c']],
    ['group', ['a'], ['b', 'c'], ['a', 'b', 'c']],
    ['group', ['a', 'b', 'c'], ['b', 'c'], ['a']],
    ['group', ['b'], ['b', 'c'], ['b', 'c']],
  ] as const)('%s on %j with %j gives %j', (mode, current, uuids, expected) => {
    expect(reduceSelection([...current], { mode, uuids: [...uuids] })).toEqual(expected);
  });
});

describe('suggestedSurvivor', () => {
  const clusters = [cluster(['a', 'b'], [], 'a'), cluster(['c', 'd'], [], 'd')];

  it('needs at least two selected tags', () => {
    expect(suggestedSurvivor(clusters, ['a'])).toBeNull();
  });

  it('takes the first cluster whose suggestion is selected', () => {
    expect(suggestedSurvivor(clusters, ['d', 'c'])).toBe('d');
    expect(suggestedSurvivor(clusters, ['a', 'd'])).toBe('a');
  });

  it('is null when no suggestion is among the selection', () => {
    expect(suggestedSurvivor(clusters, ['b', 'c'])).toBeNull();
    expect(suggestedSurvivor([cluster(['x'], [], null)], ['x', 'y'])).toBeNull();
  });
});
