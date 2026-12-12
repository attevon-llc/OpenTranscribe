/**
 * API service for collection sharing operations
 */
import axiosInstance from '$lib/axios';
import { fetchAllPages } from '$lib/paging/fetchAllPages';
import type {
  Share,
  ShareCreateRequest,
  ShareUpdateRequest,
  SharedCollection,
} from '$lib/types/groups';

export class SharingApi {
  /** Every share of the collection, newest first, walking the keyset pages. */
  static async fetchCollectionShares(collectionUuid: string): Promise<Share[]> {
    return fetchAllPages(async (cursor) => {
      const response = await axiosInstance.get(`/collections/${collectionUuid}/shares`, {
        params: { cursor: cursor ?? undefined },
      });
      return response.data;
    });
  }

  static async shareCollection(collectionUuid: string, data: ShareCreateRequest): Promise<Share> {
    const response = await axiosInstance.post(`/collections/${collectionUuid}/shares`, data);
    return response.data;
  }

  static async updateSharePermission(
    collectionUuid: string,
    shareUuid: string,
    data: ShareUpdateRequest
  ): Promise<Share> {
    const response = await axiosInstance.put(
      `/collections/${collectionUuid}/shares/${shareUuid}`,
      data
    );
    return response.data;
  }

  static async revokeShare(collectionUuid: string, shareUuid: string): Promise<void> {
    await axiosInstance.delete(`/collections/${collectionUuid}/shares/${shareUuid}`);
  }

  static async fetchSharedCollections(): Promise<SharedCollection[]> {
    const response = await axiosInstance.get('/collections/shared-with-me');
    return response.data;
  }
}
