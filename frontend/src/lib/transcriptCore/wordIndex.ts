/**
 * Word index: which word is being spoken at time t, and which word sits under a character offset
 * (plan `docs/design/v080_live_and_media_ux_plan.md` section 2.3).
 *
 * Typed arrays and binary search, so a 20,000-word transcript costs O(log n) per frame and no
 * per-word object or DOM node. The index is built per segment text. It is fail-safe: offsets that
 * are not monotonic or do not lie inside the text return `null`, and the caller falls back to
 * segment-level highlight rather than highlighting the wrong word.
 */

/**
 * `[start_s, end_s, char_start, char_end, score]` (end offsets exclusive), in word order. `score` is
 * the recogniser's confidence from 0 to 1; it is null or absent when the server stored none.
 */
export type WordTuple = readonly [number, number, number, number, (number | null)?];

export interface WordIndex {
  starts: Float64Array;
  ends: Float64Array;
  c0: Uint32Array;
  c1: Uint32Array;
  /** Confidence per word (0 to 1); 1 where none was stored, so "unknown" is never "unsure". */
  scores: Float32Array;
}

/** Index of the last element of `values` that is <= `x`, or -1 (values ascending). */
function lastAtOrBefore(values: ArrayLike<number>, x: number): number {
  let lo = 0;
  let hi = values.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    if ((values[mid] as number) <= x) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return found;
}

/** A well-formed word: finite ordered times, a non-empty integer range inside `textLength`. */
function wellFormed(w: WordTuple, textLength: number): boolean {
  const [start, end, c0, c1] = w;
  return (
    Number.isFinite(start) &&
    Number.isFinite(end) &&
    end >= start &&
    Number.isInteger(c0) &&
    Number.isInteger(c1) &&
    c0 >= 0 &&
    c1 > c0 &&
    c1 <= textLength
  );
}

/**
 * Build the index, or `null` when `words` is empty, malformed, overlapping or out of order
 * (in time or in characters).
 */
export function buildWordIndex(text: string, words: readonly WordTuple[]): WordIndex | null {
  const n = words.length;
  if (n === 0) return null;
  const idx: WordIndex = {
    starts: new Float64Array(n),
    ends: new Float64Array(n),
    c0: new Uint32Array(n),
    c1: new Uint32Array(n),
    scores: new Float32Array(n),
  };
  for (let i = 0; i < n; i++) {
    const w = words[i] as WordTuple;
    if (!wellFormed(w, text.length)) return null;
    if (i > 0 && (w[0] < (idx.starts[i - 1] as number) || w[2] < (idx.c1[i - 1] as number))) {
      return null;
    }
    idx.starts[i] = w[0];
    idx.ends[i] = w[1];
    idx.c0[i] = w[2];
    idx.c1[i] = w[3];
    idx.scores[i] = typeof w[4] === 'number' && Number.isFinite(w[4]) ? w[4] : 1;
  }
  return idx;
}

/** The word being spoken at `t` seconds (`start <= t < end`), or -1 in a gap or outside. */
export function wordAt(index: WordIndex, t: number): number {
  const i = lastAtOrBefore(index.starts, t);
  return i >= 0 && t < (index.ends[i] as number) ? i : -1;
}

/** The word under a character offset (a caret at a word's end counts), or -1 between words. */
export function wordAtOffset(index: WordIndex, charOffset: number): number {
  const i = lastAtOrBefore(index.c0, charOffset);
  return i >= 0 && charOffset <= (index.c1[i] as number) ? i : -1;
}
