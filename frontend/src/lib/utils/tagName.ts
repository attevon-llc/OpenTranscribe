/**
 * Client-side mirror of the backend tag-name rules (`backend/app/services/tags/tag_service.py`).
 *
 * Python's `str.isspace` and `str.lower` are the reference: the names a browser accepts must
 * normalize to the same key the server compares, so a typed name can be compared with a tag already
 * on the file before the request is made. Lengths are counted in Unicode code points.
 */

/** Width of the stored name column, in code points. */
export const MAX_TAG_NAME_LENGTH = 50;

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
