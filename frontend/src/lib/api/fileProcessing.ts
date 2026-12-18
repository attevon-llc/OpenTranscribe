import axiosInstance from '$lib/axios';

/**
 * Stop a file that is being processed (`POST /files/{file_uuid}/cancel`). The route answers 400
 * unless the file's status is `processing` and it has an active task, and needs editor access.
 */
export async function cancelFileProcessing(fileUuid: string): Promise<void> {
  await axiosInstance.post(`/files/${encodeURIComponent(fileUuid)}/cancel`);
}
