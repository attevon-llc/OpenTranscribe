/**
 * Previous/Next paging over a keyset (cursor) list API.
 *
 * The server hands out only a `next_cursor`, never a page number: a page is "the rows after
 * this one", so rows added or removed elsewhere in the list never shift it. Going back means
 * remembering the cursor each visited page was loaded with, which is this stack. Page 1 is
 * loaded with no cursor (`null`).
 *
 * The same module holds the walk over every page (`fetchAllPages`) for callers that need the
 * whole list at once: one small module is one build chunk, and the entry chunks list every
 * chunk (`scripts/check-bundle-budget.mjs`).
 */

/** Opaque cursors from the server, newest last. */
export interface CursorPages {
  /** The cursor each visited page was loaded with; `cursors[0]` is page 1's `null`. */
  readonly cursors: readonly (string | null)[];
  /** Which of `cursors` is showing (0 = page 1). */
  readonly index: number;
}

export function firstPage(): CursorPages {
  return { cursors: [null], index: 0 };
}

/** The cursor to load the current page with (`null` for page 1). */
export function currentCursor(pages: CursorPages): string | null {
  return pages.cursors[pages.index] ?? null;
}

/** 1-based number of the page showing, for a "Page N" label. */
export function pageNumber(pages: CursorPages): number {
  return pages.index + 1;
}

export function hasPrevious(pages: CursorPages): boolean {
  return pages.index > 0;
}

/** Move forward to the page after the current one, loaded with the current page's `next_cursor`. */
export function nextPage(pages: CursorPages, nextCursor: string): CursorPages {
  return {
    cursors: [...pages.cursors.slice(0, pages.index + 1), nextCursor],
    index: pages.index + 1,
  };
}

/** Move back one page; page 1 stays page 1. */
export function previousPage(pages: CursorPages): CursorPages {
  return { cursors: pages.cursors, index: Math.max(0, pages.index - 1) };
}

/**
 * Every row of a keyset (cursor) paged list, for callers that need the whole list at once
 * (pickers, dropdowns, the share modal). Walks `next_cursor` until the server says there is no
 * next page. A cursor walk cannot repeat or skip a row when the list changes mid-walk, which a
 * page-number walk could; the page cap only stops a server that never ends the list.
 */
const MAX_WALK_PAGES = 50;

export interface CursorPage<T> {
  items: T[];
  next_cursor: string | null;
}

export async function fetchAllPages<T>(
  fetchPage: (cursor: string | null) => Promise<CursorPage<T>>,
  maxPages = MAX_WALK_PAGES
): Promise<T[]> {
  const rows: T[] = [];
  let cursor: string | null = null;
  for (let page = 0; page < maxPages; page++) {
    const result: CursorPage<T> = await fetchPage(cursor);
    rows.push(...result.items);
    if (!result.next_cursor) return rows;
    cursor = result.next_cursor;
  }
  throw new Error(`the list did not end within ${maxPages} pages`);
}
