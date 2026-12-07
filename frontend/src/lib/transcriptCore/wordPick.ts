/**
 * Click to seek (plan section 2.3): the word under a pointer, found without a span per word.
 *
 * `document.caretPositionFromPoint` (Baseline 2025, MDN) gives a text node and an offset; older
 * WebKit and Blink only have `caretRangeFromPoint`. The node offset is converted to an offset
 * into the segment's text, and `wordAtOffset` turns that into a word. A drag that selects text
 * never seeks. Keyboard users seek per segment; words are not tab stops.
 */
import { wordAtOffset, type WordIndex } from '$lib/transcriptCore/wordIndex';

export interface CaretPoint {
  node: Node;
  offset: number;
}

/** The caret under viewport point (x, y), or `null` where the browser has neither API. */
export function caretAtPoint(x: number, y: number): CaretPoint | null {
  if (typeof document.caretPositionFromPoint === 'function') {
    const pos = document.caretPositionFromPoint(x, y);
    return pos ? { node: pos.offsetNode, offset: pos.offset } : null;
  }
  if (typeof document.caretRangeFromPoint === 'function') {
    const range = document.caretRangeFromPoint(x, y);
    return range ? { node: range.startContainer, offset: range.startOffset } : null;
  }
  return null;
}

/** Characters of text under `root` before (node, nodeOffset), or -1 if the node is outside it. */
export function offsetInRoot(root: Node, node: Node, nodeOffset: number): number {
  if (!root.contains(node)) return -1;
  const range = document.createRange();
  range.selectNodeContents(root);
  range.setEnd(node, nodeOffset);
  return range.toString().length;
}

/**
 * The word index under viewport point (x, y) inside `root` (the element holding the segment
 * text), or -1: no index, a non-collapsed selection, no caret API, or the point is between words.
 */
export function wordIndexAtPoint(
  root: Node,
  index: WordIndex | null,
  x: number,
  y: number
): number {
  if (!index || !window.getSelection()?.isCollapsed) return -1;
  const caret = caretAtPoint(x, y);
  if (!caret) return -1;
  const offset = offsetInRoot(root, caret.node, caret.offset);
  return offset < 0 ? -1 : wordAtOffset(index, offset);
}
