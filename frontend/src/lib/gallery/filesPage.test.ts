import { describe, it, expect, vi, beforeEach } from 'vitest';

const h = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('$lib/axios', () => ({ default: { get: h.get } }));

import { fetchFilesPage, pageMeta } from './filesPage';

const params = new URLSearchParams('limit=20');
const file = (uuid: string) => ({ uuid }) as never;
beforeEach(() => vi.clearAllMocks());

describe('fetchFilesPage', () => {
  it('reads /files paginated bodies', async () => {
    h.get.mockResolvedValue({
      data: {
        items: [file('a')],
        total: 9,
        limit: 50,
        next_cursor: null,
        has_more: false,
      },
    });
    const page = await fetchFilesPage(null, params);
    expect(h.get).toHaveBeenCalledWith('/files', { params });
    expect(page).toMatchObject({ source: 'files', empty: false, items: [{ uuid: 'a' }] });
  });

  it('reads a collection page from the collection route', async () => {
    h.get.mockResolvedValue({ data: [file('a')] });
    const page = await fetchFilesPage('c1', params);
    expect(h.get).toHaveBeenCalledWith('/collections/c1/media', { params });
    expect(page).toMatchObject({ source: 'collection', raw: null, items: [{ uuid: 'a' }] });
  });

  it('flags an unrecognised body as empty', async () => {
    h.get.mockResolvedValue({ data: { weird: true } });
    expect(await fetchFilesPage(null, params)).toMatchObject({ items: [], empty: true });
  });
});

describe('pageMeta', () => {
  const fallback = { page: 2, pageSize: 2, total: 2, hasMore: false, nextCursor: null };

  it('records the server cursor, limit and total, keeping the client page counter', () => {
    const page = {
      items: [],
      source: 'files',
      empty: false,
      raw: { limit: 10, total: 99, next_cursor: 'c3', has_more: true },
    } as never;
    expect(pageMeta(page, fallback)).toEqual({
      page: 2,
      pageSize: 10,
      total: 99,
      hasMore: true,
      nextCursor: 'c3',
    });
  });

  it('reads a later page (no total) the same way for both routes', () => {
    const later = { limit: 10, total: null, next_cursor: null, has_more: false };
    for (const source of ['files', 'collection']) {
      const page = { items: [], source, empty: false, raw: later } as never;
      expect(pageMeta(page, fallback)).toEqual({
        page: 2,
        pageSize: 10,
        total: null,
        hasMore: false,
        nextCursor: null,
      });
    }
  });

  it('treats a flat /files array as one whole page unless appending, and a flat collection list as nothing', () => {
    const flat = { items: [], source: 'files', empty: false, raw: null } as never;
    expect(pageMeta(flat, fallback)).toEqual(fallback);
    expect(pageMeta(flat, fallback, false)).toBeNull();
    const flatCollection = { items: [], source: 'collection', empty: false, raw: null } as never;
    expect(pageMeta(flatCollection, fallback)).toBeNull();
  });

  it('records nothing for an empty body', () => {
    expect(pageMeta({ items: [], source: 'files', empty: true, raw: null }, fallback)).toBeNull();
  });
});
