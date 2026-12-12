import { describe, expect, it, vi } from 'vitest';
import { fetchAllPages } from './fetchAllPages';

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
