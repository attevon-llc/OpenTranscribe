import { describe, it, expect } from 'vitest';
import * as tagName from './tagName';

/**
 * Behaviour table for the name helpers. Rows involving U+001C..U+001F, U+0085,
 * U+FEFF and astral characters are deliberately absent: they are where the
 * client and the backend currently disagree.
 */
describe('MAX_TAG_NAME_LENGTH', () => {
  it('is the stored column width', () => {
    expect(tagName.MAX_TAG_NAME_LENGTH).toBe(50);
  });
});

describe('normalizeTagName rows', () => {
  it.each([
    ['Interview', 'interview'],
    ['Q3_Earnings', 'q3 earnings'],
    ['  Foo__Bar--baz  ', 'foo bar baz'],
    ['  team   alpha ', 'team alpha'],
    ['-foo-', 'foo'],
    ['a - b', 'a b'],
    ['A_b-C d', 'a b c d'],
    ['-', ''],
    ['__', ''],
    ['  --__  ', ''],
    [' - _ ', ''],
    ['', ''],
    ['a\tb\nc', 'a b c'],
    ['a b', 'a b'],
    ['ÉCOLE', 'école'],
    ['ΟΔΟΣ', 'οδος'],
    ['İstanbul', 'i̇stanbul'],
    ['#tag/one!', '#tag/one!'],
    ['Café #1 / Q&A', 'café #1 / q&a'],
    ['😀 Party', '😀 party'],
  ])('normalizes %j to %j', (input, expected) => {
    expect(tagName.normalizeTagName(input)).toBe(expected);
  });

  it('gives an empty string for a falsy value', () => {
    expect(tagName.normalizeTagName(undefined as unknown as string)).toBe('');
    expect(tagName.normalizeTagName(null as unknown as string)).toBe('');
  });

  it('does not limit the length', () => {
    expect(tagName.normalizeTagName('X'.repeat(60))).toBe('x'.repeat(60));
  });
});

describe('cleanTagName rows', () => {
  it.each([
    ['Interview', 'Interview'],
    ['Q3_Earnings', 'Q3_Earnings'],
    ['  Foo__Bar--baz  ', 'Foo__Bar--baz'],
    ['  team   alpha ', 'team   alpha'],
    ['-foo-', '-foo-'],
    ['a - b', 'a - b'],
    ['-', '-'],
    ['__', '__'],
    ['  --__  ', '--__'],
    [' - _ ', '- _'],
    ['', ''],
    ['a\tb\nc', 'a\tb\nc'],
    ['ÉCOLE', 'ÉCOLE'],
  ])('cleans %j to %j', (input, expected) => {
    expect(tagName.cleanTagName(input)).toBe(expected);
  });

  it('gives an empty string for a falsy value', () => {
    expect(tagName.cleanTagName(undefined as unknown as string)).toBe('');
  });

  it('keeps a name of exactly the maximum width and cuts one character past it', () => {
    expect(tagName.cleanTagName('x'.repeat(50))).toBe('x'.repeat(50));
    expect(tagName.cleanTagName('x'.repeat(51))).toBe('x'.repeat(50));
  });

  it('trims again after the cut so the stored name never ends in a space', () => {
    expect(tagName.cleanTagName(`${'x'.repeat(49)} tail`)).toBe('x'.repeat(49));
    expect(tagName.cleanTagName(`${'x'.repeat(48)}  tail`)).toBe('x'.repeat(48));
  });

  it('trims before the cut so leading padding does not eat the budget', () => {
    expect(tagName.cleanTagName(`   ${'y'.repeat(50)}`)).toBe('y'.repeat(50));
  });
});

describe('similarityRatio blocks', () => {
  it.each([
    ['abxcd', 'cdabx', 0.6],
    ['abcabc', 'abc', 0.666667],
    ['xaby', 'abxy', 0.75],
    ['aabb', 'abab', 0.75],
    ['night', 'nacht', 0.6],
    ['abcdxyz', 'xyzabcd', 0.571429],
    ['kitten', 'sitting', 0.615385],
    ['ab', 'ac', 0.5],
    ['a', 'b', 0],
  ])('scores %s against %s as %s (value taken from Python difflib)', (a, b, expected) => {
    expect(tagName.similarityRatio(a, b)).toBeCloseTo(expected, 6);
  });

  it('scores identical strings 1 and a string against an empty one 0', () => {
    expect(tagName.similarityRatio('abc', 'abc')).toBe(1);
    expect(tagName.similarityRatio('', 'x')).toBe(0);
    expect(tagName.similarityRatio('x', '')).toBe(0);
  });
});

describe('namesAreSimilar thresholds', () => {
  it('compares the normalized forms, so punctuation variants of one name are equal', () => {
    expect(tagName.namesAreSimilar('Q3_Earnings', 'q3-earnings')).toBe(true);
  });

  it('uses 0.85 by default: 0.8 is not similar, 0.909 is', () => {
    expect(tagName.namesAreSimilar('abcde', 'abcdf')).toBe(false);
    expect(tagName.namesAreSimilar('q3 earnings', 'q4 earnings')).toBe(true);
  });

  it('accepts a score exactly at the threshold and rejects one just above it', () => {
    expect(tagName.namesAreSimilar('ab', 'ac', 0.5)).toBe(true);
    expect(tagName.namesAreSimilar('ab', 'ac', 0.51)).toBe(false);
  });

  it('honours a custom threshold in both directions', () => {
    expect(tagName.namesAreSimilar('q3 earnings', 'q4 earnings', 0.95)).toBe(false);
    expect(tagName.namesAreSimilar('abcde', 'abcdf', 0.8)).toBe(true);
  });

  it('is false when either side normalizes to nothing, even if both are identical', () => {
    expect(tagName.namesAreSimilar('___', '___')).toBe(false);
    expect(tagName.namesAreSimilar('interview', '--')).toBe(false);
    expect(tagName.namesAreSimilar('', '')).toBe(false);
  });
});

describe('findSimilarTagName ordering', () => {
  it('returns the first hit in candidate order, not the best one', () => {
    expect(tagName.findSimilarTagName('q3 earnings', ['q4 earnings', 'q3 earnings'])).toBe(
      'q4 earnings'
    );
    expect(tagName.findSimilarTagName('q3 earnings', ['q3 earnings', 'q4 earnings'])).toBe(
      'q3 earnings'
    );
  });

  it('returns the candidate as supplied, not its normalized form', () => {
    expect(tagName.findSimilarTagName('interview', ['Interview_Notes', 'Interviews'])).toBe(
      'Interviews'
    );
  });

  it('is null when the name normalizes to nothing, however the candidates look', () => {
    expect(tagName.findSimilarTagName('  --  ', ['--', 'anything'])).toBeNull();
    expect(tagName.findSimilarTagName('', ['anything'])).toBeNull();
  });

  it('is null for no candidates', () => {
    expect(tagName.findSimilarTagName('interview', [])).toBeNull();
  });

  it('passes a custom threshold through to every comparison', () => {
    expect(tagName.findSimilarTagName('abcde', ['abcdf'])).toBeNull();
    expect(tagName.findSimilarTagName('abcde', ['abcdf'], 0.8)).toBe('abcdf');
  });
});
