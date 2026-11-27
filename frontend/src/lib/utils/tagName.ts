/**
 * Client-side mirror of the backend tag-name rules (`backend/app/services/tag_service.py`).
 *
 * Python's `str.isspace` and `str.lower` are the reference: the names a browser accepts must
 * normalize to the same key the server compares, so a typed name can be matched to an existing
 * tag before the request is made. Lengths are counted in Unicode code points.
 */

/** Width of the stored name column, in code points. */
export const MAX_TAG_NAME_LENGTH = 50;

/** Backend `FUZZY_MATCH_THRESHOLD`: the ratio at which two normalized names are "close". */
const SIMILARITY_THRESHOLD = 0.85;

// Python `str.isspace`: U+0009..U+000D, U+001C..U+0020, U+0085, U+00A0, U+1680, U+2000..U+200A,
// U+2028, U+2029, U+202F, U+205F, U+3000. JS `\s` differs (it counts U+FEFF, misses U+001C..U+001F
// and U+0085), so the class is spelled out.
const SPACE_CLASS =
  '\\u0009-\\u000D\\u001C-\\u0020\\u0085\\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029\\u202F\\u205F\\u3000';
const SPACE_RUN = new RegExp(`[${SPACE_CLASS}]+`, 'gu');
const SPACE_EDGES = new RegExp(`^[${SPACE_CLASS}]+|[${SPACE_CLASS}]+$`, 'gu');

function stripSpace(text: string): string {
  return text.replace(SPACE_EDGES, '');
}

function firstCodePoints(text: string, limit: number): string {
  // Iterating a string yields whole code points, so an emoji is never cut in half.
  const points = Array.from(text);
  return points.length <= limit ? text : points.slice(0, limit).join('');
}

/** The comparison key: lower-cased, `-`/`_` runs and whitespace runs collapsed to one space. */
export function normalizeTagName(name: string): string {
  if (!name) return '';
  return stripSpace(name.toLowerCase().replace(/[-_]+/gu, ' ').replace(SPACE_RUN, ' '));
}

/** The name to send: stripped, at most 50 code points, case and inner spacing untouched. */
export function cleanTagName(name: string): string {
  if (!name) return '';
  return stripSpace(firstCodePoints(stripSpace(name), MAX_TAG_NAME_LENGTH));
}

/** Cuts `value` to 50 code points without stripping anything. */
export function clampTagNameLength(value: string): string {
  return firstCodePoints(value, MAX_TAG_NAME_LENGTH);
}

/**
 * `input` handler for a tag-name field: clamps what was typed or pasted and returns it.
 * The element is only written when the clamp changed something, so a normal keystroke never
 * moves the caret.
 */
export function clampTagNameInput(event: Event): string {
  const field = event.currentTarget as HTMLInputElement;
  const clamped = clampTagNameLength(field.value);
  if (clamped !== field.value) field.value = clamped;
  return clamped;
}

interface Block {
  aStart: number;
  bStart: number;
  size: number;
}

/** Longest common block of `a[aLow, aHigh)` and `b[bLow, bHigh)`; earliest in `a`, then in `b`. */
function longestCommonBlock(
  a: string[],
  b: string[],
  aLow: number,
  aHigh: number,
  bLow: number,
  bHigh: number
): Block {
  let best: Block = { aStart: aLow, bStart: bLow, size: 0 };
  // `run[j]` = length of the common suffix ending at a[i - 1], b[j - 1].
  let run = new Map<number, number>();
  for (let i = aLow; i < aHigh; i++) {
    const next = new Map<number, number>();
    for (let j = bLow; j < bHigh; j++) {
      if (a[i] !== b[j]) continue;
      const size = (run.get(j - 1) ?? 0) + 1;
      next.set(j, size);
      if (size > best.size) best = { aStart: i - size + 1, bStart: j - size + 1, size };
    }
    run = next;
  }
  return best;
}

function matchedCount(
  a: string[],
  b: string[],
  aLow: number,
  aHigh: number,
  bLow: number,
  bHigh: number
): number {
  if (aLow >= aHigh || bLow >= bHigh) return 0;
  const block = longestCommonBlock(a, b, aLow, aHigh, bLow, bHigh);
  if (block.size === 0) return 0;
  return (
    block.size +
    matchedCount(a, b, aLow, block.aStart, bLow, block.bStart) +
    matchedCount(a, b, block.aStart + block.size, aHigh, block.bStart + block.size, bHigh)
  );
}

/**
 * Python `difflib.SequenceMatcher(None, a, b).ratio()` over code points (no junk heuristics):
 * twice the matched length over the combined length; two empty strings give 1.
 */
export function similarityRatio(a: string, b: string): number {
  const left = Array.from(a);
  const right = Array.from(b);
  const total = left.length + right.length;
  if (total === 0) return 1;
  return (2 * matchedCount(left, right, 0, left.length, 0, right.length)) / total;
}

/** Whether two names are the same tag or a near miss, compared on their normalized forms. */
export function namesAreSimilar(
  a: string,
  b: string,
  threshold: number = SIMILARITY_THRESHOLD
): boolean {
  const left = normalizeTagName(a);
  const right = normalizeTagName(b);
  if (!left || !right) return false;
  return left === right || similarityRatio(left, right) >= threshold;
}

/** The first candidate (in the order given) that is close to `name`, as supplied; else null. */
export function findSimilarTagName(
  name: string,
  candidates: string[],
  threshold: number = SIMILARITY_THRESHOLD
): string | null {
  if (!normalizeTagName(name)) return null;
  return candidates.find((candidate) => namesAreSimilar(name, candidate, threshold)) ?? null;
}
