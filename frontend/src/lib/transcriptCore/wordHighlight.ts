/**
 * Active-word highlight through the CSS Custom Highlight API (plan section 2.3): a `Range` over
 * the existing text, so no DOM mutation and no per-word `<span>` even in a 20,000-word
 * transcript. The colour is `::highlight(ot-active-word)` in `styles/word-highlight.css`
 * (`--highlight-word-bg`); the text keeps its colour, weight and size, so nothing reflows.
 *
 * Browser support (MDN, "CSS Custom Highlight API" and `CSS.highlights`; Baseline 2025: Chrome
 * 105, Safari 17.2, Firefox 140). Without it `createWordHighlighter` is a no-op and the page keeps
 * today's segment-level highlight. Feature detection is `'highlights' in CSS`, never a user agent.
 */
import '$styles/word-highlight.css';

/** The highlight name `word-highlight.css` styles. */
export const ACTIVE_WORD_HIGHLIGHT = 'ot-active-word';

export function highlightsSupported(): boolean {
  return typeof CSS !== 'undefined' && 'highlights' in CSS && typeof Highlight !== 'undefined';
}

/**
 * A `Range` over characters `[c0, c1)` of the text under `root`, counted across its text nodes
 * (so inline markup such as a search `<mark>` does not matter). `null` if the offsets do not lie
 * inside the text.
 */
export function rangeForOffsets(root: Node, c0: number, c1: number): Range | null {
  if (!(c0 >= 0 && c1 > c0)) return null;
  const range = document.createRange();
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let seen = 0;
  let started = false;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const length = node.nodeValue?.length ?? 0;
    if (!started && c0 < seen + length) {
      range.setStart(node, c0 - seen);
      started = true;
    }
    if (started && c1 <= seen + length) {
      range.setEnd(node, c1 - seen);
      return range;
    }
    seen += length;
  }
  return null;
}

export interface WordHighlighter {
  /** False when the browser lacks the API; every method is then a no-op. */
  readonly supported: boolean;
  /** Highlight `range` (and nothing else); `null` clears. */
  show(range: Range | null): void;
  clear(): void;
  /** Remove the registration. Call from the view's cleanup. */
  destroy(): void;
}

export interface RangesHighlighter {
  /** False when the browser lacks the API; every method is then a no-op. */
  readonly supported: boolean;
  /** Highlight exactly these ranges (replacing any before). */
  showAll(ranges: readonly Range[]): void;
  clear(): void;
  destroy(): void;
}

/**
 * A highlight of many ranges under one name, for marks that stay (the uncertain-word underline),
 * where `createWordHighlighter` follows one moving word. Same registry rule: one per name per page.
 */
export function createRangesHighlighter(name: string): RangesHighlighter {
  if (!highlightsSupported()) {
    const noop = () => {};
    return { supported: false, showAll: noop, clear: noop, destroy: noop };
  }
  const highlight = new Highlight();
  CSS.highlights.set(name, highlight);
  return {
    supported: true,
    showAll(ranges) {
      highlight.clear();
      for (const range of ranges) highlight.add(range);
    },
    clear() {
      highlight.clear();
    },
    destroy() {
      highlight.clear();
      if (CSS.highlights.get(name) === highlight) CSS.highlights.delete(name);
    },
  };
}

/**
 * One highlighter per highlight name per page: the registry is global, so a second highlighter of
 * the same name replaces the first.
 */
export function createWordHighlighter(name: string = ACTIVE_WORD_HIGHLIGHT): WordHighlighter {
  if (!highlightsSupported()) {
    const noop = () => {};
    return { supported: false, show: noop, clear: noop, destroy: noop };
  }
  const highlight = new Highlight();
  CSS.highlights.set(name, highlight);
  return {
    supported: true,
    show(range) {
      highlight.clear();
      if (range) highlight.add(range);
    },
    clear() {
      highlight.clear();
    },
    destroy() {
      highlight.clear();
      if (CSS.highlights.get(name) === highlight) CSS.highlights.delete(name);
    },
  };
}
