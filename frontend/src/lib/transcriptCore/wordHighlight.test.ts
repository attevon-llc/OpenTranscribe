import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ACTIVE_WORD_HIGHLIGHT,
  createRangesHighlighter,
  createWordHighlighter,
  highlightsSupported,
  rangeForOffsets,
} from '$lib/transcriptCore/wordHighlight';

/** The slice of the CSS Custom Highlight API the module touches; jsdom has none of it. */
class FakeHighlight {
  ranges = new Set<Range>();
  add(range: Range) {
    this.ranges.add(range);
    return this;
  }
  clear() {
    this.ranges.clear();
  }
}

function installHighlightApi(): Map<string, FakeHighlight> {
  const registry = new Map<string, FakeHighlight>();
  vi.stubGlobal('Highlight', FakeHighlight);
  vi.stubGlobal('CSS', { highlights: registry });
  return registry;
}

function root(html: string): HTMLElement {
  const el = document.createElement('p');
  el.innerHTML = html;
  document.body.append(el);
  return el;
}

afterEach(() => {
  vi.unstubAllGlobals();
  document.body.innerHTML = '';
});

describe('highlightsSupported', () => {
  it('is false without CSS.highlights (jsdom, older browsers)', () => {
    expect(highlightsSupported()).toBe(false);
  });

  it('is true once the registry and Highlight exist', () => {
    installHighlightApi();
    expect(highlightsSupported()).toBe(true);
  });
});

describe('rangeForOffsets', () => {
  it('spans a word inside one text node', () => {
    const range = rangeForOffsets(root('hello brave world'), 6, 11);
    expect(range?.toString()).toBe('brave');
  });

  it('spans text nodes split by inline markup (a search <mark> inside the segment)', () => {
    const range = rangeForOffsets(root('hello <mark>brave</mark> world'), 3, 14);
    expect(range?.toString()).toBe('lo brave wo');
  });

  it('is null when the offsets fall outside the text', () => {
    expect(rangeForOffsets(root('hello'), 2, 99)).toBeNull();
    expect(rangeForOffsets(root('hello'), 4, 4)).toBeNull();
  });
});

describe('createWordHighlighter', () => {
  beforeEach(() => {
    installHighlightApi();
  });

  it('registers one named highlight and moves it to the shown range', () => {
    const registry = installHighlightApi();
    const el = root('hello brave world');
    const highlighter = createWordHighlighter();
    const first = rangeForOffsets(el, 0, 5);
    const second = rangeForOffsets(el, 6, 11);
    highlighter.show(first);
    expect([...(registry.get(ACTIVE_WORD_HIGHLIGHT)?.ranges ?? [])]).toEqual([first]);
    highlighter.show(second);
    expect([...(registry.get(ACTIVE_WORD_HIGHLIGHT)?.ranges ?? [])]).toEqual([second]);
  });

  it('clears the highlight for null and for clear()', () => {
    const registry = installHighlightApi();
    const el = root('hello brave');
    const highlighter = createWordHighlighter();
    highlighter.show(rangeForOffsets(el, 0, 5));
    highlighter.show(null);
    expect(registry.get(ACTIVE_WORD_HIGHLIGHT)?.ranges.size).toBe(0);
    highlighter.show(rangeForOffsets(el, 0, 5));
    highlighter.clear();
    expect(registry.get(ACTIVE_WORD_HIGHLIGHT)?.ranges.size).toBe(0);
  });

  it('removes its registration on destroy, but not another highlighter that replaced it', () => {
    const registry = installHighlightApi();
    const a = createWordHighlighter();
    a.destroy();
    expect(registry.has(ACTIVE_WORD_HIGHLIGHT)).toBe(false);
    const b = createWordHighlighter();
    const c = createWordHighlighter();
    b.destroy();
    expect(registry.has(ACTIVE_WORD_HIGHLIGHT)).toBe(true);
    c.destroy();
    expect(registry.has(ACTIVE_WORD_HIGHLIGHT)).toBe(false);
  });

  it('can carry another highlight name (low-confidence words reuse it)', () => {
    const registry = installHighlightApi();
    createWordHighlighter('ot-low-conf');
    expect(registry.has('ot-low-conf')).toBe(true);
  });
});

describe('without the Highlight API', () => {
  it('is a no-op that never throws, so the page keeps segment-level highlight', () => {
    vi.unstubAllGlobals();
    const highlighter = createWordHighlighter();
    const range = rangeForOffsets(root('hello'), 0, 5);
    expect(() => {
      highlighter.show(range);
      highlighter.clear();
      highlighter.destroy();
    }).not.toThrow();
    expect(highlighter.supported).toBe(false);
  });
});

describe('createRangesHighlighter', () => {
  it('registers one named highlight holding exactly the ranges shown', () => {
    const registry = installHighlightApi();
    const el = root('hello brave world');
    const marks = createRangesHighlighter('ot-low-conf');
    const first = rangeForOffsets(el, 0, 5);
    const second = rangeForOffsets(el, 12, 17);
    marks.showAll([first, second].filter((r): r is Range => r !== null));
    expect([...(registry.get('ot-low-conf')?.ranges ?? [])]).toEqual([first, second]);
    marks.showAll([]);
    expect(registry.get('ot-low-conf')?.ranges.size).toBe(0);
    marks.destroy();
    expect(registry.has('ot-low-conf')).toBe(false);
  });

  it('is a no-op without the API', () => {
    const marks = createRangesHighlighter('ot-low-conf');
    expect(marks.supported).toBe(false);
    expect(() => marks.showAll([])).not.toThrow();
  });
});
