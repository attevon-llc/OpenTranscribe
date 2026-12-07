import { describe, expect, it } from 'vitest';
import {
  CJK_LINE_CHARS,
  LATIN_LINE_CHARS,
  captionLines,
  fitLineChars,
  maxLineChars,
} from '$lib/live/captionLines';
import type { TurnBlock } from '$lib/live/turnBlocks';

function block(over: Partial<TurnBlock>): TurnBlock {
  return {
    key: 'k',
    speaker: 1,
    startS: 0,
    endS: 1,
    committed: '',
    tail: '',
    settled: true,
    lastCommittedId: null,
    relabelsApplied: 0,
    ...over,
  };
}

const opts = { maxChars: 20, maxLines: 2, joiner: ' ', prefixChars: () => 0 };

describe('captionLines', () => {
  it('is empty before the first word', () => {
    expect(captionLines([], opts)).toEqual([]);
    expect(captionLines([block({})], opts)).toEqual([]);
  });

  it('wraps at word boundaries within the character limit', () => {
    const lines = captionLines([block({ committed: 'the quick brown fox jumps over' })], {
      ...opts,
      maxLines: 5,
    });
    expect(lines.map((l) => l.committed)).toEqual(['the quick brown fox', 'jumps over']);
    for (const line of lines) expect(line.committed.length).toBeLessThanOrEqual(20);
  });

  it('keeps only the newest lines, so a completed line rolls the oldest one off', () => {
    const lines = captionLines(
      [block({ committed: 'one two three four five six seven eight nine ten' })],
      opts
    );
    expect(lines).toHaveLength(2);
    expect(lines.at(-1)?.committed.endsWith('ten')).toBe(true);
  });

  it('keeps a stable key per line so a rolled-up line is not re-created', () => {
    const before = captionLines([block({ committed: 'the quick brown fox jumps' })], {
      ...opts,
      maxLines: 5,
    });
    const after = captionLines([block({ committed: 'the quick brown fox jumps over' })], {
      ...opts,
      maxLines: 5,
    });
    expect(after[0]?.key).toBe(before[0]?.key);
  });

  it('marks the unstable tail apart from committed text', () => {
    const [line] = captionLines([block({ committed: 'hello there', tail: 'my fri' })], opts);
    expect(line?.committed).toBe('hello there');
    expect(line?.tail).toBe('my fri');
  });

  it('starts a new line with the speaker label when the speaker changes', () => {
    const lines = captionLines(
      [
        block({ key: 'a', speaker: 1, committed: 'hi' }),
        block({ key: 'b', speaker: 2, committed: 'hello' }),
      ],
      opts
    );
    expect(lines.map((l) => [l.speaker, l.showSpeaker])).toEqual([
      [1, true],
      [2, true],
    ]);
  });

  it('shows the speaker only on the first line of a turn', () => {
    const lines = captionLines([block({ committed: 'the quick brown fox jumps over' })], {
      ...opts,
      maxLines: 5,
    });
    expect(lines.map((l) => l.showSpeaker)).toEqual([true, false]);
  });

  it('leaves room on the first line for the speaker prefix', () => {
    const lines = captionLines([block({ committed: 'alpha beta gamma delta' })], {
      ...opts,
      maxLines: 5,
      prefixChars: () => 10,
    });
    expect(lines[0]?.committed.length).toBeLessThanOrEqual(10);
  });

  it('breaks a language written without spaces by character count', () => {
    const lines = captionLines([block({ committed: 'これは長い日本語の字幕です', tail: '続き' })], {
      ...opts,
      maxChars: 6,
      maxLines: 9,
      joiner: '',
    });
    for (const line of lines)
      expect(Array.from(line.committed + line.tail).length).toBeLessThanOrEqual(6);
    expect(lines.map((l) => l.committed + l.tail).join('')).toBe('これは長い日本語の字幕です続き');
  });

  it('puts an over-long single word on its own line instead of dropping it', () => {
    const lines = captionLines([block({ committed: 'internationalization is long' })], {
      ...opts,
      maxChars: 10,
      maxLines: 5,
    });
    expect(lines[0]?.committed).toBe('internationalization');
  });
});

describe('maxLineChars', () => {
  it('allows 42 characters for languages with spaces and 16 for those without', () => {
    expect(maxLineChars(' ')).toBe(LATIN_LINE_CHARS);
    expect(maxLineChars('')).toBe(CJK_LINE_CHARS);
    expect([LATIN_LINE_CHARS, CJK_LINE_CHARS]).toEqual([42, 16]);
  });
});

describe('fitLineChars', () => {
  it('uses the language limit while nothing can be measured', () => {
    expect(fitLineChars(' ', 0, 0)).toBe(42);
    expect(fitLineChars('', 0, 40)).toBe(16);
  });

  it('keeps 42 characters on a wide stage with small text', () => {
    expect(fitLineChars(' ', 1920, 24)).toBe(42);
  });

  it('shortens the line so it stays within 68% of the stage at large text', () => {
    const chars = fitLineChars(' ', 1000, 55);
    expect(chars).toBeLessThan(42);
    expect(chars * 55 * 0.55).toBeLessThanOrEqual(1000 * 0.68);
  });

  it('counts a CJK glyph as a full em', () => {
    expect(fitLineChars('', 1000, 80)).toBe(8);
  });

  it('never drops below a readable minimum', () => {
    expect(fitLineChars(' ', 200, 80)).toBe(8);
  });
});
