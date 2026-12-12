/**
 * One keyset page of the gallery's file list from `GET /files` or `GET /collections/{id}/media`
 * (both `{items, total, limit, next_cursor, has_more}`; a legacy flat array is still read).
 */
import axiosInstance from '$lib/axios';
import type { MediaFile } from '$lib/types/media';

export interface PageMeta {
  /** How many pages are loaded (1 after the first fetch); a client counter, not a server field. */
  page: number;
  pageSize: number;
  /** Files matching the filters: the first page carries it, a later page `null` (keep the old). */
  total: number | null;
  hasMore: boolean;
  /** Cursor of the page after the loaded ones; `null` once the last page is loaded. */
  nextCursor: string | null;
}

interface RawPage {
  items?: MediaFile[];
  total?: number | null;
  limit?: number;
  next_cursor?: string | null;
  has_more?: boolean;
}

export interface FilesPage {
  items: MediaFile[];
  /** The server's pagination fields, absent for a flat array or an unrecognised body. */
  raw: RawPage | null;
  /** Which endpoint answered: collection pages default their missing fields, `/files` ones do not. */
  source: 'collection' | 'files';
  /** True when the body was neither a page nor an array. */
  empty: boolean;
}

export async function fetchFilesPage(
  collectionId: string | null,
  params: URLSearchParams
): Promise<FilesPage> {
  if (collectionId !== null) {
    const { data } = await axiosInstance.get(`/collections/${collectionId}/media`, { params });
    return {
      items: data.items || data,
      raw: data.items ? data : null,
      source: 'collection',
      empty: false,
    };
  }
  const { data } = await axiosInstance.get('/files', { params });
  if (data && data.items) return { items: data.items, raw: data, source: 'files', empty: false };
  if (Array.isArray(data)) return { items: data, raw: null, source: 'files', empty: false };
  return { items: [], raw: null, source: 'files', empty: true };
}

/**
 * The pagination to record for a loaded page, or null when the body carried none.
 * `fallback` supplies the client-side page counter and fills a field a body omits; a flat array
 * (no paging fields) is one whole page, recorded only when `recordFlat`.
 */
export function pageMeta(page: FilesPage, fallback: PageMeta, recordFlat = true): PageMeta | null {
  const r = page.raw;
  if (r) {
    return {
      page: fallback.page,
      pageSize: r.limit || fallback.pageSize,
      total: r.total ?? null,
      hasMore: Boolean(r.next_cursor),
      nextCursor: r.next_cursor ?? null,
    };
  }
  if (page.empty || !recordFlat || page.source === 'collection') return null;
  return { ...fallback, hasMore: false, nextCursor: null };
}
