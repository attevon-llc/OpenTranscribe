/**
 * Match transcript text against what a search query looks for (#1076 SQ-H).
 *
 * The query is parsed ONCE, on the server (`services/search/query_view`, fed by
 * `query_syntax.parse_query`), and `/search` and `/search/count` return the result as a
 * `QueryMatchView`: the words and phrases to find (`include`) and the `-word` exclusions
 * (`exclude`). This module never reads query syntax; it only applies that view to text, so the
 * in-file find bar and the results page's transcript view agree with the results page about
 * what a query means (phrases, `-x`, `OR`, `word*`).
 *
 * Matching is literal and case-insensitive (Ctrl+F style): a plain word matches inside longer
 * words, a phrase needs its words adjacent (any whitespace between them), a prefix word
 * extends to the end of the word. The index also matches stems, so a stemmed hit
 * ("running" for "run") can be on the results page without a literal match here; that gap is
 * pre-existing and is not widened by this module.
 */

export interface QueryMatchItem {
  text: string;
  phrase: boolean;
  prefix: boolean;
}

export interface QueryMatchView {
  include: QueryMatchItem[];
  exclude: QueryMatchItem[];
}

export interface TextRange {
  start: number;
  length: number;
}

const REGEX_SPECIALS = /[.*+?^${}()|[\]\\]/g;
const WORD_CHAR = '[\\p{L}\\p{N}_]';

function escapeRegex(text: string): string {
  return text.replace(REGEX_SPECIALS, '\\$&');
}

function patternFor(item: QueryMatchItem): RegExp | null {
  const words = item.text.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return null;
  const body = words.map(escapeRegex).join('\\s+');
  if (item.prefix) return new RegExp(`(?<!${WORD_CHAR})${body}${WORD_CHAR}*`, 'giu');
  return new RegExp(body, 'giu');
}

/** Every non-overlapping occurrence of one item in `text`. */
export function itemRanges(text: string, item: QueryMatchItem): TextRange[] {
  const pattern = text ? patternFor(item) : null;
  if (!pattern) return [];
  return Array.from(text.matchAll(pattern), (m) => ({ start: m.index ?? 0, length: m[0].length }));
}

/** Ranges of every `include` item, sorted, with overlapping or touching ranges merged. */
export function includeRanges(text: string, view: QueryMatchView): TextRange[] {
  const all = view.include.flatMap((item) => itemRanges(text, item));
  all.sort((a, b) => a.start - b.start || b.length - a.length);
  const merged: TextRange[] = [];
  for (const range of all) {
    const last = merged[merged.length - 1];
    if (last && range.start <= last.start + last.length) {
      last.length = Math.max(last.length, range.start + range.length - last.start);
    } else {
      merged.push({ ...range });
    }
  }
  return merged;
}

/** Whether `text` contains any `-word` / `-"phrase"` the query excludes. */
export function hasExcluded(text: string, view: QueryMatchView): boolean {
  return view.exclude.some((item) => itemRanges(text, item).length > 0);
}

/** Whether any `include` item occurs in `text` (used for speaker labels). */
export function includesAny(text: string, view: QueryMatchView): boolean {
  return view.include.some((item) => itemRanges(text, item).length > 0);
}

/**
 * The view for a query whose parse is not available (no file to ask the server about, or the
 * request failed): the trimmed query as one literal word, which is what the find bar always did.
 */
export function literalView(query: string): QueryMatchView {
  const text = query.trim();
  return { include: text ? [{ text, phrase: false, prefix: false }] : [], exclude: [] };
}

function readItems(value: unknown): QueryMatchItem[] | null {
  if (!Array.isArray(value)) return null;
  const items: QueryMatchItem[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== 'object' || typeof (entry as QueryMatchItem).text !== 'string') {
      return null;
    }
    const { text, phrase, prefix } = entry as Partial<QueryMatchItem> & { text: string };
    items.push({ text, phrase: phrase === true, prefix: prefix === true });
  }
  return items;
}

/** A `QueryMatchView` from a response body, or `null` when the body does not carry one. */
export function readQueryMatchView(value: unknown): QueryMatchView | null {
  if (!value || typeof value !== 'object') return null;
  const include = readItems((value as QueryMatchView).include);
  const exclude = readItems((value as QueryMatchView).exclude);
  return include && exclude ? { include, exclude } : null;
}
