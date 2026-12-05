import { describe, expect, it } from 'vitest';
import {
  hasExcluded,
  includeRanges,
  includesAny,
  itemRanges,
  literalView,
  readQueryMatchView,
  type QueryMatchItem,
  type QueryMatchView,
} from './queryMatcher';

const word = (text: string): QueryMatchItem => ({ text, phrase: false, prefix: false });
const phrase = (text: string): QueryMatchItem => ({ text, phrase: true, prefix: false });
const prefix = (text: string): QueryMatchItem => ({ text, phrase: false, prefix: true });
const view = (include: QueryMatchItem[], exclude: QueryMatchItem[] = []): QueryMatchView => ({
  include,
  exclude,
});

describe('itemRanges', () => {
  it('matches a word case-insensitively, including inside longer words', () => {
    expect(itemRanges('Plan the planning', word('plan'))).toEqual([
      { start: 0, length: 4 },
      { start: 9, length: 4 },
    ]);
  });

  it('needs the words of a phrase adjacent, with any whitespace between them', () => {
    expect(itemRanges('the next \n quarter, then next year', phrase('next quarter'))).toEqual([
      { start: 4, length: 14 },
    ]);
    expect(itemRanges('next year, a quarter', phrase('next quarter'))).toEqual([]);
  });

  it('extends a prefix item to the end of the word and starts at a word boundary', () => {
    expect(itemRanges('plan planning replan', prefix('plan'))).toEqual([
      { start: 0, length: 4 },
      { start: 5, length: 8 },
    ]);
  });

  it('treats regex characters in the query as text', () => {
    expect(itemRanges('cost (est.) is $5', word('(est.)'))).toEqual([{ start: 5, length: 6 }]);
    expect(itemRanges('anything', word('.*'))).toEqual([]);
  });

  it('finds nothing for blank items or text', () => {
    expect(itemRanges('abc', word('  '))).toEqual([]);
    expect(itemRanges('', word('a'))).toEqual([]);
  });
});

describe('includeRanges', () => {
  it('merges overlapping ranges of different items into one', () => {
    const v = view([phrase('next quarter'), word('quarter plan')]);
    expect(includeRanges('the next quarter plan', v)).toEqual([{ start: 4, length: 17 }]);
  });

  it('returns ranges in text order across items (OR groups are all marked)', () => {
    const v = view([word('budget'), word('plan')]);
    expect(includeRanges('plan then budget', v)).toEqual([
      { start: 0, length: 4 },
      { start: 10, length: 6 },
    ]);
  });
});

describe('exclusions and speaker labels', () => {
  it('reports a segment holding an excluded word or phrase', () => {
    const v = view([word('plan')], [word('budget'), phrase('old plan')]);
    expect(hasExcluded('the plan is fine', v)).toBe(false);
    expect(hasExcluded('the Budget plan', v)).toBe(true);
    expect(hasExcluded('an old   plan', v)).toBe(true);
  });

  it('matches a speaker label against the include items only', () => {
    const v = view([word('ana')], [word('bob')]);
    expect(includesAny('Ana Smith', v)).toBe(true);
    expect(includesAny('Bob', v)).toBe(false);
  });
});

describe('literalView and readQueryMatchView', () => {
  it('turns a query into one literal word, trimmed', () => {
    expect(literalView('  hello world ')).toEqual(view([word('hello world')]));
    expect(literalView('   ')).toEqual(view([]));
  });

  it('reads a wire view and defaults the flags', () => {
    expect(readQueryMatchView({ include: [{ text: 'a' }], exclude: [] })).toEqual(
      view([word('a')])
    );
  });

  it('rejects anything that is not a view', () => {
    expect(readQueryMatchView(undefined)).toBeNull();
    expect(readQueryMatchView({ include: 'a', exclude: [] })).toBeNull();
    expect(readQueryMatchView({ include: [{ nope: 1 }], exclude: [] })).toBeNull();
  });
});
