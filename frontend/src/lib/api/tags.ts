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

/** FastAPI reads a repeated key (`?k=a&k=b`); axios would send `k[]` for an array param. */
function repeated(key: string, values: string[]): URLSearchParams {
  const query = new URLSearchParams();
  for (const value of values) query.append(key, value);
  return query;
}

export async function listTags(filters: TagListFilters = {}): Promise<TagWithCount[]> {
  const params: Record<string, string | boolean> = {};
  if (filters.unused) params.unused = true;
  if (filters.colliding) params.colliding = true;
  if (filters.scope && filters.scope !== 'all') params.scope = filters.scope;
  const response = await axiosInstance.get<TagWithCount[]>('/tags', { params });
  return response.data;
}

export async function createTag(name: string): Promise<Tag> {
  const response = await axiosInstance.post<Tag>('/tags', { name });
  return response.data;
}

export async function addTagToFile(fileUuid: string, name: string): Promise<Tag> {
  const response = await axiosInstance.post<Tag>(`/tags/files/${fileUuid}/tags`, { name });
  return response.data;
}

export async function removeTagFromFile(fileUuid: string, tagName: string): Promise<void> {
  await axiosInstance.delete(`/tags/files/${fileUuid}/tags/${encodeURIComponent(tagName)}`);
}

export async function listFilesForTag(tagUuid: string, limit = 50): Promise<TagFileList> {
  const response = await axiosInstance.get<TagFileList>(`/tags/${tagUuid}/files`, {
    params: { limit },
  });
  return response.data;
}

/** The tags on a file selection, each with how many of the selected files carry it. */
export async function listTagsOnFiles(fileUuids: string[]): Promise<TagOnSelection[]> {
  const response = await axiosInstance.get<TagOnSelection[]>('/tags/for-files', {
    params: repeated('file_uuids', fileUuids),
  });
  return response.data;
}

export async function listTagShares(tagUuid: string): Promise<TagShareTarget[]> {
  const response = await axiosInstance.get<TagShareTarget[]>(`/tags/${tagUuid}/shares`);
  return response.data;
}

export async function shareTag(tagUuid: string, payload: TagShareCreate): Promise<TagShareTarget> {
  const response = await axiosInstance.post<TagShareTarget>(`/tags/${tagUuid}/shares`, payload);
  return response.data;
}

export async function revokeTagShare(tagUuid: string, shareUuid: string): Promise<void> {
  await axiosInstance.delete(`/tags/${tagUuid}/shares/${shareUuid}`);
}

export async function listTagCollisions(): Promise<TagCollisionCluster[]> {
  const response = await axiosInstance.get<TagCollisionCluster[]>('/tags/collisions');
  return response.data;
}

export async function getTagImpact(tagUuids: string[]): Promise<TagImpact> {
  const response = await axiosInstance.get<TagImpact>('/tags/impact', {
    params: repeated('tag_uuids', tagUuids),
  });
  return response.data;
}

export async function renameTag(
  tagUuid: string,
  payload: TagRenameRequest
): Promise<TagMutationResult> {
  const response = await axiosInstance.patch<TagMutationResult>(`/tags/${tagUuid}`, {
    name: payload.name,
    confirm_merge: payload.confirm_merge ?? false,
  });
  return response.data;
}

export async function mergeTags(
  targetUuid: string,
  sourceUuids: string[]
): Promise<TagMutationResult> {
  const response = await axiosInstance.post<TagMutationResult>(`/tags/${targetUuid}/merge`, {
    source_uuids: sourceUuids,
  });
  return response.data;
}

export async function deleteTags(tagUuids: string[]): Promise<TagMutationResult> {
  const response = await axiosInstance.delete<TagMutationResult>('/tags', {
    params: repeated('tag_uuids', tagUuids),
  });
  return response.data;
}

export async function promoteTags(tagUuids: string[]): Promise<TagMutationResult> {
  const response = await axiosInstance.post<TagMutationResult>('/tags/promote', {
    tag_uuids: tagUuids,
  });
  return response.data;
}

/** Add or remove one tag on many files; one result per file, so a refusal is not an exception. */
export function bulkTagFiles(
  fileUuids: string[],
  action: BulkTagAction,
  tagName: string
): Promise<BulkTagActionResult[]> {
  return postBulkAction<BulkTagActionResult>({
    file_uuids: fileUuids,
    action,
    tag_name: tagName,
  });
}
