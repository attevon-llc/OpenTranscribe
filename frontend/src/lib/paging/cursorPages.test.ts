import { describe, expect, it, vi } from 'vitest';
import {
  currentCursor,
  fetchAllPages,
  firstPage,
  hasPrevious,
  nextPage,
  pageNumber,
  previousPage,
} from './cursorPages';

describe('cursorPages', () => {
  it('starts on page 1 with no cursor and nothing before it', () => {
    const p = firstPage();
    expect(currentCursor(p)).toBeNull();
    expect(pageNumber(p)).toBe(1);
    expect(hasPrevious(p)).toBe(false);
    expect(previousPage(p)).toEqual(p);
  });

  it('walks forward with each next_cursor and back to the cursor each page was loaded with', () => {
    let p = nextPage(firstPage(), 'c2');
    p = nextPage(p, 'c3');
    expect([currentCursor(p), pageNumber(p), hasPrevious(p)]).toEqual(['c3', 3, true]);
    p = previousPage(p);
    expect(currentCursor(p)).toBe('c2');
    p = previousPage(p);
    expect(currentCursor(p)).toBeNull();
  });

  it('forgets the pages ahead when it goes forward from an earlier page', () => {
    let p = nextPage(nextPage(firstPage(), 'c2'), 'c3');
    p = nextPage(previousPage(previousPage(p)), 'other');
    expect(p.cursors).toEqual([null, 'other']);
    expect(currentCursor(p)).toBe('other');
  });
});

describe('fetchAllPages', () => {
  it('follows next_cursor until the last page and keeps every row in order', async () => {
    const pages: Record<string, { items: number[]; next_cursor: string | null }> = {
      first: { items: [1, 2], next_cursor: 'c2' },
      c2: { items: [3, 4], next_cursor: 'c3' },
      c3: { items: [5], next_cursor: null },
    };
    const fetchPage = vi.fn(async (cursor: string | null) => pages[cursor ?? 'first']!);
    expect(await fetchAllPages(fetchPage)).toEqual([1, 2, 3, 4, 5]);
    expect(fetchPage.mock.calls.map(([c]) => c)).toEqual([null, 'c2', 'c3']);
  });

  it('refuses a list that never ends instead of looping forever', async () => {
    const fetchPage = vi.fn(async () => ({ items: [1], next_cursor: 'again' }));
    await expect(fetchAllPages(fetchPage, 3)).rejects.toThrow('3 pages');
    expect(fetchPage).toHaveBeenCalledTimes(3);
  });
});
