/**
 * Every match of a query in one file, paged by an opaque cursor (`GET /search/occurrences`).
 *
 * The "Show all matches in this file" list (#1076 SQ-P). The server pages with a point in time
 * and `search_after`; the client only hands back `next_cursor`, never an offset. A cursor the
 * server did not issue for this query and file is a 400; one whose point in time expired (the
 * list sat idle for a minute) is a 410, and the list restarts from the top.
 */
import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

export type FileMatchPage = components['schemas']['FileMatchPage'];
export type FileMatch = components['schemas']['FileMatch'];

/** Matches per request: one screenful of the list. */
export const FILE_MATCH_PAGE_SIZE = 50;

export async function listFileMatches(
  query: string,
  fileUuid: string,
  cursor: string | null = null,
  signal?: AbortSignal
): Promise<FileMatchPage> {
  const params: Record<string, string | number> = {
    q: query,
    file_uuid: fileUuid,
    limit: FILE_MATCH_PAGE_SIZE,
  };
  if (cursor) params.cursor = cursor;
  const { data } = await axiosInstance.get<FileMatchPage>('/search/occurrences', {
    params,
    signal,
  });
  if (!Array.isArray(data?.occurrences)) throw new Error('Malformed match list response');
  return data;
}

/** The list's point in time expired: start it again from the first page. */
export function isExpiredCursor(error: unknown): boolean {
  return (error as { response?: { status?: number } })?.response?.status === 410;
}
