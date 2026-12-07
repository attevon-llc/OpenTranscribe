import { afterEach, describe, expect, it, vi } from 'vitest';
import { buildWordIndex } from '$lib/transcriptCore/wordIndex';
import { caretAtPoint, offsetInRoot, wordIndexAtPoint } from '$lib/transcriptCore/wordPick';

const TEXT = 'hello brave world';
const INDEX = buildWordIndex(TEXT, [
  [0, 0.4, 0, 5],
  [0.5, 0.9, 6, 11],
  [1, 1.4, 12, 17],
]);

function root(html: string): HTMLElement {
  const el = document.createElement('p');
  el.innerHTML = html;
  document.body.append(el);
  return el;
}

/** jsdom has neither caret API; each test installs the one it needs. */
function stubCaretPosition(node: Node, offset: number) {
  Object.defineProperty(document, 'caretPositionFromPoint', {
    configurable: true,
    value: () => ({ offsetNode: node, offset }),
  });
}
function stubCaretRange(node: Node, offset: number) {
  Object.defineProperty(document, 'caretRangeFromPoint', {
    configurable: true,
    value: () => ({ startContainer: node, startOffset: offset }),
  });
}

afterEach(() => {
  Reflect.deleteProperty(document, 'caretPositionFromPoint');
  Reflect.deleteProperty(document, 'caretRangeFromPoint');
  window.getSelection()?.removeAllRanges();
  document.body.innerHTML = '';
  vi.restoreAllMocks();
});

describe('offsetInRoot', () => {
  it('counts characters across inline markup', () => {
    const el = root('hello <mark>brave</mark> world');
    const world = el.lastChild as Text;
    expect(offsetInRoot(el, world, 3)).toBe(6 + 5 + 3);
    const brave = el.querySelector('mark')?.firstChild as Text;
    expect(offsetInRoot(el, brave, 2)).toBe(8);
  });

  it('handles an element-container caret (child index)', () => {
    const el = root('hello world');
    expect(offsetInRoot(el, el, 1)).toBe(11);
  });

  it('is -1 for a node outside the root', () => {
    const el = root('hello');
    const other = root('elsewhere');
    expect(offsetInRoot(el, other.firstChild as Text, 1)).toBe(-1);
  });
});

describe('caretAtPoint', () => {
  it('prefers caretPositionFromPoint', () => {
    const el = root('hello');
    const text = el.firstChild as Text;
    stubCaretPosition(text, 2);
    expect(caretAtPoint(1, 1)).toEqual({ node: text, offset: 2 });
  });

  it('falls back to caretRangeFromPoint', () => {
    const el = root('hello');
    const text = el.firstChild as Text;
    stubCaretRange(text, 3);
    expect(caretAtPoint(1, 1)).toEqual({ node: text, offset: 3 });
  });

  it('is null where neither API exists', () => {
    expect(caretAtPoint(1, 1)).toBeNull();
  });
});

describe('wordIndexAtPoint', () => {
  it('maps a click inside a word to that word', () => {
    const el = root(TEXT);
    stubCaretPosition(el.firstChild as Text, 8);
    expect(wordIndexAtPoint(el, INDEX, 5, 5)).toBe(1);
  });

  it('maps through inline markup to the right word', () => {
    const el = root('hello <mark>brave</mark> world');
    stubCaretPosition(el.lastChild as Text, 3);
    expect(wordIndexAtPoint(el, INDEX, 5, 5)).toBe(2);
  });

  it('never seeks after a drag that selected text', () => {
    const el = root(TEXT);
    stubCaretPosition(el.firstChild as Text, 8);
    const range = document.createRange();
    range.setStart(el.firstChild as Text, 0);
    range.setEnd(el.firstChild as Text, 5);
    window.getSelection()?.addRange(range);
    expect(wordIndexAtPoint(el, INDEX, 5, 5)).toBe(-1);
  });

  it('is -1 between words, without an index, or without a caret API', () => {
    const spaced = buildWordIndex('hello  brave', [
      [0, 0.4, 0, 5],
      [0.5, 0.9, 7, 12],
    ]);
    const el = root('hello  brave');
    stubCaretPosition(el.firstChild as Text, 6);
    expect(wordIndexAtPoint(el, spaced, 5, 5)).toBe(-1);
    expect(wordIndexAtPoint(el, null, 5, 5)).toBe(-1);
    Reflect.deleteProperty(document, 'caretPositionFromPoint');
    expect(wordIndexAtPoint(el, spaced, 5, 5)).toBe(-1);
  });
});
