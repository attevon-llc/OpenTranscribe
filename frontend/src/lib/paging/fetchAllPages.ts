/**
 * Every row of a keyset (cursor) paged list, for callers that need the whole list at once
 * (pickers, dropdowns, the share modal). Walks `next_cursor` until the server says there is no
 * next page. A cursor walk cannot repeat or skip a row when the list changes mid-walk, which a
 * page-number walk could; the page cap only stops a server that never ends the list.
 */
export const MAX_WALK_PAGES = 50;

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
