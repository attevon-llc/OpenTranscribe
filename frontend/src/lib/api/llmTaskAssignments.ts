/**
 * API client for per-task LLM connection assignment (`/api/llm-settings/task-assignments`).
 *
 * Wire types are aliases of the generated contract. A task with no assignment follows the
 * user's default connection; the server answers which connection each task resolves to now.
 */
import axiosInstance from '$lib/axios';
import type { components } from '$lib/api/generated/openapi';

type Schemas = components['schemas'];

export type LLMTaskAssignment = Schemas['LLMTaskAssignmentOut'];
export type LLMTaskAssignments = Schemas['LLMTaskAssignmentsList'];

const BASE = '/llm-settings/task-assignments';

export class LLMTaskAssignmentsApi {
  /** Every task with the caller's assignment and the connection it resolves to. */
  static async list(): Promise<LLMTaskAssignments> {
    const response = await axiosInstance.get(BASE);
    return response.data;
  }

  /** Assign a connection to a task, or remove the assignment with `null`. */
  static async assign(
    task: LLMTaskAssignment['task'],
    llmConfigUuid: string | null
  ): Promise<LLMTaskAssignment> {
    const response = await axiosInstance.put(`${BASE}/${task}`, {
      llm_config_uuid: llmConfigUuid,
    });
    return response.data;
  }
}
