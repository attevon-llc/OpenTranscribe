import type { AxiosRequestConfig, AxiosResponse } from 'axios';
import axiosInstance from '$lib/axios';
import { postBulkAction } from '$lib/api/bulkActions';
import type {
  BulkTagAction,
  BulkTagActionResult,
  Tag,
  TagCollisionCluster,
  TagFileList,
  TagImpact,
  TagListFilters,
  TagMutationResult,
  TagOnSelection,
  TagRenameRequest,
  TagShareCreate,
  TagShareTarget,
  TagWithCount,
} from '$lib/types/tag';

/*
 * Transport for `/api/tags` and the tag half of the files API. Nothing is filtered, sorted or
 * counted here and errors propagate untouched: callers turn them into messages with
 * `getErrorMessage`. Paths stay literal so the route-has-a-caller scanner can find them.
 */

const bodyOf = <T>(response: AxiosResponse<T>): T => response.data;

/**
 * FastAPI reads a repeated key (`?k=a&k=b`); axios' default would send `k[]=a&k[]=b`. Axios'
 * documented `indexes: null` serializer option drops the brackets.
 */
const REPEATED_KEYS: Pick<AxiosRequestConfig, 'paramsSerializer'> = {
  paramsSerializer: { indexes: null },
};

export const listTags = (filters: TagListFilters = {}): Promise<TagWithCount[]> =>
  axiosInstance
    .get<TagWithCount[]>('/tags', {
      // axios leaves undefined values out of the query string.
      params: {
        unused: filters.unused || undefined,
        colliding: filters.colliding || undefined,
        scope: filters.scope === 'all' ? undefined : filters.scope,
      },
    })
    .then(bodyOf);

/** The existing tag a typed name most likely means (same folded name or a near miss), or null. */
export const findSimilarTag = (name: string): Promise<Tag | null> =>
  axiosInstance.get<Tag | null>('/tags/similar', { params: { name } }).then(bodyOf);

export const createTag = (name: string): Promise<Tag> =>
  axiosInstance.post<Tag>('/tags', { name }).then(bodyOf);

export const addTagToFile = (fileUuid: string, name: string): Promise<Tag> =>
  axiosInstance.post<Tag>(`/tags/files/${fileUuid}/tags`, { name }).then(bodyOf);

export async function removeTagFromFile(fileUuid: string, tagName: string): Promise<void> {
  await axiosInstance.delete(`/tags/files/${fileUuid}/tags/${encodeURIComponent(tagName)}`);
}

export const listFilesForTag = (tagUuid: string, limit = 50): Promise<TagFileList> =>
  axiosInstance.get<TagFileList>(`/tags/${tagUuid}/files`, { params: { limit } }).then(bodyOf);

/** The tags on a file selection, each with how many of the selected files carry it. */
export const listTagsOnFiles = (fileUuids: string[]): Promise<TagOnSelection[]> =>
  axiosInstance
    .get<TagOnSelection[]>('/tags/for-files', {
      params: { file_uuids: fileUuids },
      ...REPEATED_KEYS,
    })
    .then(bodyOf);

export const listTagShares = (tagUuid: string): Promise<TagShareTarget[]> =>
  axiosInstance.get<TagShareTarget[]>(`/tags/${tagUuid}/shares`).then(bodyOf);

export const shareTag = (tagUuid: string, payload: TagShareCreate): Promise<TagShareTarget> =>
  axiosInstance.post<TagShareTarget>(`/tags/${tagUuid}/shares`, payload).then(bodyOf);

export async function revokeTagShare(tagUuid: string, shareUuid: string): Promise<void> {
  await axiosInstance.delete(`/tags/${tagUuid}/shares/${shareUuid}`);
}

export const listTagCollisions = (): Promise<TagCollisionCluster[]> =>
  axiosInstance.get<TagCollisionCluster[]>('/tags/collisions').then(bodyOf);

export const getTagImpact = (tagUuids: string[]): Promise<TagImpact> =>
  axiosInstance
    .get<TagImpact>('/tags/impact', { params: { tag_uuids: tagUuids }, ...REPEATED_KEYS })
    .then(bodyOf);

export const renameTag = (tagUuid: string, payload: TagRenameRequest): Promise<TagMutationResult> =>
  axiosInstance
    .patch<TagMutationResult>(`/tags/${tagUuid}`, {
      name: payload.name,
      confirm_merge: payload.confirm_merge ?? false,
    })
    .then(bodyOf);

export const mergeTags = (targetUuid: string, sourceUuids: string[]): Promise<TagMutationResult> =>
  axiosInstance
    .post<TagMutationResult>(`/tags/${targetUuid}/merge`, { source_uuids: sourceUuids })
    .then(bodyOf);

export const deleteTags = (tagUuids: string[]): Promise<TagMutationResult> =>
  axiosInstance
    .delete<TagMutationResult>('/tags', { params: { tag_uuids: tagUuids }, ...REPEATED_KEYS })
    .then(bodyOf);

export const promoteTags = (tagUuids: string[]): Promise<TagMutationResult> =>
  axiosInstance.post<TagMutationResult>('/tags/promote', { tag_uuids: tagUuids }).then(bodyOf);

/** Add or remove one tag on many files; one result per file, so a refusal is not an exception. */
export const bulkTagFiles = (
  fileUuids: string[],
  action: BulkTagAction,
  tagName: string
): Promise<BulkTagActionResult[]> =>
  postBulkAction<BulkTagActionResult>({ file_uuids: fileUuids, action, tag_name: tagName });
