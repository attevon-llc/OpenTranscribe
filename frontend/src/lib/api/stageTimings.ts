import type { components } from '$lib/api/generated/openapi';
import axiosInstance from '$lib/axios';

/** One persisted run of one stage, as `GET /files/{uuid}/stage-timings` serves it (#1171). */
export type StageRecord = components['schemas']['StageRecordOut'];
type StageTimingsPage = components['schemas']['StageTimingsResponse'];

// A file has a few dozen records; the bound only stops a runaway cursor.
const MAX_PAGES = 10;

/** Every stage record of a file, in start order, following the server's `next_after`. */
export async function fetchStageTimings(fileUuid: string): Promise<StageRecord[]> {
  const records: StageRecord[] = [];
  let after: string | null = null;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const response: { data: StageTimingsPage } = await axiosInstance.get(
      `/files/${fileUuid}/stage-timings`,
      { params: after ? { after } : {} }
    );
    records.push(...response.data.records);
    after = response.data.next_after;
    if (!after) break;
  }
  return records;
}
