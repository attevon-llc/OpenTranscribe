import axiosInstance from '$lib/axios';
import { fetchAllPages } from '$lib/paging/cursorPages';
import type { Collection, CollectionVisibility } from '$lib/types/collection';

/**
 * Collection operations that have their own route, and the one way to list collections (every
 * page). Create/edit still live in `CollectionsPanel.svelte`; visibility is here because it has a single owner-only endpoint
 * (`PATCH /collections/{uuid}/visibility`, issue #1275) and `PUT` deliberately does not accept it.
 */
export type CollectionOwnership = 'mine' | 'shared' | 'all';
/** `id`: creation order. `usage`: most visible files first (the server's order, ties by id). */
export type CollectionSort = 'id' | 'usage';

export class CollectionsApi {
  /**
   * Every collection the caller may see in the active tenant, walking the keyset pages of
   * `GET /collections` (`ownership` defaults to own and shared, as the pickers want).
   */
  static async list(
    ownership: CollectionOwnership = 'all',
    sort: CollectionSort = 'id'
  ): Promise<Collection[]> {
    return fetchAllPages(async (cursor) => {
      const response = await axiosInstance.get('/collections', {
        params: { ownership, sort, limit: 1000, cursor: cursor ?? undefined },
      });
      return response.data;
    });
  }

  /**
   * Restrict an organization collection to its named people, or open it to the whole
   * organization. 403 for anyone but its creator or an organization admin, 404 for someone who
   * cannot see it, 422 for a personal collection.
   */
  static async setVisibility(uuid: string, visibility: CollectionVisibility): Promise<Collection> {
    const response = await axiosInstance.patch(`/collections/${uuid}/visibility`, { visibility });
    return response.data;
  }
}
