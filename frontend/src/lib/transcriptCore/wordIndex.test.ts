import { describe, it, expect } from 'vitest';
import {
  buildWordIndex,
  wordAt,
  wordAtOffset,
  type WordTuple,
} from '$lib/transcriptCore/wordIndex';

//            0123456789012345678
const TEXT = 'hello brave new world';
const WORDS: WordTuple[] = [
  [0.0, 0.4, 0, 5],
  [0.5, 0.9, 6, 11],
  [1.0, 1.2, 12, 15],
  [1.3, 1.8, 16, 21],
];

function index() {
  const built = buildWordIndex(TEXT, WORDS);
  if (!built) throw new Error('expected an index');
  return built;
}

describe('buildWordIndex', () => {
  it('stores typed arrays in word order', () => {
    const idx = index();
    expect(idx.starts).toBeInstanceOf(Float64Array);
    expect(idx.c0).toBeInstanceOf(Uint32Array);
    expect([...idx.starts]).toEqual([0, 0.5, 1, 1.3]);
    expect([...idx.ends]).toEqual([0.4, 0.9, 1.2, 1.8]);
    expect([...idx.c0]).toEqual([0, 6, 12, 16]);
    expect([...idx.c1]).toEqual([5, 11, 15, 21]);
  });

  it('keeps each word score, and treats a missing or null one as certain', () => {
    const idx = buildWordIndex('ab cd ef', [
      [0, 1, 0, 2, 0.25],
      [1, 2, 3, 5, null],
      [2, 3, 6, 8],
    ]);
    expect([...(idx?.scores ?? [])]).toEqual([0.25, 1, 1]);
  });

  it.each([
    ['no words', []],
    ['a char offset past the end of the text', [[0, 1, 0, 99]]],
    ['a negative char offset', [[0, 1, -1, 3]]],
    ['an empty word', [[0, 1, 2, 2]]],
    ['a fractional char offset', [[0, 1, 0.5, 3]]],
    [
      'overlapping char ranges',
      [
        [0, 1, 0, 6],
        [1, 2, 5, 9],
      ],
    ],
    [
      'char ranges out of order',
      [
        [1, 2, 6, 9],
        [0, 1, 0, 5],
      ],
    ],
    [
      'times out of order',
      [
        [1, 2, 0, 5],
        [0, 0.5, 6, 9],
      ],
    ],
    ['an end before its start', [[2, 1, 0, 5]]],
    ['a non-finite time', [[0, Number.NaN, 0, 5]]],
  ] as [string, WordTuple[]][])(
    'returns null for %s, so the caller falls back to segment level',
    (_what, words) => {
      expect(buildWordIndex(TEXT, words)).toBeNull();
    }
  );

  it('accepts words that touch (no gap) and a zero-duration word', () => {
    const idx = buildWordIndex('ab cd', [
      [0, 0, 0, 2],
      [0, 1, 2, 5],
    ]);
    expect([...(idx?.c1 ?? [])]).toEqual([2, 5]);
  });
});

describe('wordAt', () => {
  it('finds the word being spoken at a time', () => {
    const idx = index();
    expect(wordAt(idx, 0)).toBe(0);
    expect(wordAt(idx, 0.39)).toBe(0);
    expect(wordAt(idx, 0.5)).toBe(1);
    expect(wordAt(idx, 1.19)).toBe(2);
    expect(wordAt(idx, 1.79)).toBe(3);
  });

  it('is -1 in a gap between words and outside the segment', () => {
    const idx = index();
    expect(wordAt(idx, 0.45)).toBe(-1);
    expect(wordAt(idx, -1)).toBe(-1);
    expect(wordAt(idx, 1.8)).toBe(-1);
    expect(wordAt(idx, 99)).toBe(-1);
  });

  // The oracle is a linear scan per probe (O(n * probes)), so n stays at 1000: still ten
  // binary-search levels and thousands of probes across every word edge and gap.
  it('agrees with a linear scan over 1000 words', () => {
    const n = 1000;
    const words: WordTuple[] = [];
    let c = 0;
    for (let i = 0; i < n; i++) {
      words.push([i * 0.3, i * 0.3 + 0.2, c, c + 4]);
      c += 5;
    }
    const idx = buildWordIndex('x'.repeat(c), words);
    if (!idx) throw new Error('expected an index');
    for (let t = -0.5; t < n * 0.3 + 1; t += 0.137) {
      const expected = words.findIndex(([s, e]) => t >= s && t < e);
      expect(wordAt(idx, t)).toBe(expected);
    }
  });
});

describe('wordAtOffset', () => {
  it('finds the word under a character offset', () => {
    const idx = index();
    expect(wordAtOffset(idx, 0)).toBe(0);
    expect(wordAtOffset(idx, 3)).toBe(0);
    expect(wordAtOffset(idx, 6)).toBe(1);
    expect(wordAtOffset(idx, 20)).toBe(3);
  });

  it('counts a caret at the end of a word as that word', () => {
    expect(wordAtOffset(index(), 5)).toBe(0);
    expect(wordAtOffset(index(), 21)).toBe(3);
  });

  it('is -1 in the whitespace between words and past the text', () => {
    const idx = index();
    expect(wordAtOffset(idx, 5.5)).toBe(-1);
    expect(wordAtOffset(idx, 22)).toBe(-1);
    expect(wordAtOffset(idx, -1)).toBe(-1);
  });
});
