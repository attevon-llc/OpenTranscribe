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
