import { describe, it, expect, vi } from 'vitest';
import * as tagName from './tagName';

/**
 * The rules where JavaScript and Python disagree: the whitespace class
 * (`str.isspace`, not `\s`) and length in code points, not UTF-16 units. Every
 * expected value here was produced by Python (`str.isspace`), which is
 * what the backend's `tag_service.py` runs.
 */

const GRIN = '\u{1F600}';

describe('Python whitespace in normalizeTagName', () => {
  it.each([
    ['U+001C', 'a\u001cb'],
    ['U+001F', 'a\u001fb'],
    ['U+0085', 'a\u0085b'],
    ['U+00A0', 'a\u00a0b'],
    ['U+1680', 'a\u1680b'],
    ['U+2028', 'a\u2028b'],
    ['U+202F', 'a\u202fb'],
    ['U+205F', 'a\u205fb'],
    ['U+3000', 'a\u3000b'],
  ])('collapses %s between two letters to one space', (_name, input) => {
    expect(tagName.normalizeTagName(input)).toBe('a b');
  });

  it('keeps U+FEFF, which Python does not count as whitespace', () => {
    expect(tagName.normalizeTagName('\ufeffabc')).toBe('\ufeffabc');
    expect(tagName.normalizeTagName('\ufeff ABC')).toBe('\ufeff abc');
  });

  it.each([
    ['U+200B', 'a\u200bb'],
    ['U+180E', 'a\u180eb'],
  ])('leaves %s inside the name untouched', (_name, input) => {
    expect(tagName.normalizeTagName(input)).toBe(input);
  });

  it('strips Python whitespace at both ends', () => {
    expect(tagName.normalizeTagName('\u001f\u3000Roadmap\u0085\u2028')).toBe('roadmap');
  });

  it('collapses a mixed run of separators and whitespace to a single space', () => {
    expect(tagName.normalizeTagName('Q3 -\u00a0_  Plan')).toBe('q3 plan');
  });

  it('leaves astral characters whole and lowercases around them', () => {
    expect(tagName.normalizeTagName(`${GRIN}_Launch`)).toBe(`${GRIN} launch`);
  });
});

describe('Python whitespace in cleanTagName', () => {
  it('strips U+001F and U+0085 at the edges but keeps case and inner spacing', () => {
    expect(tagName.cleanTagName('\u001f Team  Alpha \u0085')).toBe('Team  Alpha');
  });

  it('keeps a leading U+FEFF and strips the trailing space', () => {
    expect(tagName.cleanTagName('\ufeffabc ')).toBe('\ufeffabc');
  });

  it('gives an empty string for a name made only of Python whitespace', () => {
    expect(tagName.cleanTagName('\u001c\u0085\u3000')).toBe('');
  });
});

describe('code-point length', () => {
  it('keeps 30 emoji, which are 60 UTF-16 units but only 30 characters', () => {
    const name = GRIN.repeat(30);
    expect(tagName.cleanTagName(name)).toBe(name);
    expect(tagName.normalizeTagName(name)).toBe(name);
  });

  it('cuts after the 50th code point without splitting the emoji in that position', () => {
    expect(tagName.cleanTagName(`${'x'.repeat(49)}${GRIN}y`)).toBe(`${'x'.repeat(49)}${GRIN}`);
  });

  it('cuts 60 emoji to exactly 50', () => {
    const cleaned = tagName.cleanTagName(GRIN.repeat(60));
    expect(cleaned).toBe(GRIN.repeat(tagName.MAX_TAG_NAME_LENGTH));
    expect(Array.from(cleaned)).toHaveLength(50);
  });
});

describe('clampTagNameLength', () => {
  it('cuts 60 emoji to 50 emoji', () => {
    expect(tagName.clampTagNameLength(GRIN.repeat(60))).toBe(GRIN.repeat(50));
  });

  it('keeps a leading space and counts it towards the 50', () => {
    expect(tagName.clampTagNameLength(` ${'x'.repeat(60)}`)).toBe(` ${'x'.repeat(49)}`);
  });

  it('returns a value of 50 code points or fewer unchanged, trailing spaces included', () => {
    expect(tagName.clampTagNameLength('x'.repeat(50))).toBe('x'.repeat(50));
    expect(tagName.clampTagNameLength('typing ')).toBe('typing ');
    expect(tagName.clampTagNameLength('')).toBe('');
  });

  it('never trims, even when the cut lands on whitespace', () => {
    expect(tagName.clampTagNameLength(`${'x'.repeat(49)}   tail`)).toBe(`${'x'.repeat(49)} `);
  });
});

describe('clampTagNameInput', () => {
  /** Dispatches an input event on a field whose value writes are recorded. */
  function fireOn(initial: string) {
    const field = document.createElement('input');
    let current = initial;
    const writes = vi.fn();
    Object.defineProperty(field, 'value', {
      get: () => current,
      set: (next: string) => {
        writes(next);
        current = next;
      },
    });
    let returned: string | undefined;
    field.addEventListener('input', (event) => {
      returned = tagName.clampTagNameInput(event);
    });
    field.dispatchEvent(new Event('input'));
    return { returned, writes, value: () => current };
  }

  it('writes the clamped value back into an over-long field and returns it', () => {
    const run = fireOn(GRIN.repeat(55));
    expect(run.returned).toBe(GRIN.repeat(50));
    expect(run.value()).toBe(GRIN.repeat(50));
    expect(run.writes).toHaveBeenCalledTimes(1);
    expect(run.writes).toHaveBeenCalledWith(GRIN.repeat(50));
  });

  it('leaves a field within the limit alone and returns its text as typed', () => {
    const run = fireOn('  draft ');
    expect(run.returned).toBe('  draft ');
    expect(run.writes).not.toHaveBeenCalled();
  });
});
