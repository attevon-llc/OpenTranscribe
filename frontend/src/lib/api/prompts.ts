/**
 * API client for prompts management
 */

import axiosInstance from '$lib/axios';
import { fetchAllPages } from '$lib/paging/fetchAllPages';

export interface SummaryPrompt {
  uuid: string; // UUID - primary identifier from backend
  name: string;
  description: string | null;
  prompt_text: string;
  is_system_default: boolean;
  user_id: string | null; // UUID
  content_type: string | null;
  is_active: boolean;
  is_shared?: boolean;
  shared_at?: string;
  shared_by?: string; // UUID of the user who shared the prompt
  shared_by_name?: string;
  tags?: string[];
  usage_count?: number;
  author_name?: string;
  author_role?: string;
  is_owner?: boolean;
  created_at: string;
  updated_at: string;
  linked_collections?: Array<{ uuid: string; name: string }>;
}

export interface SummaryPromptCreate {
  name: string;
  description?: string;
  prompt_text: string;
  content_type?: string;
  is_active?: boolean;
  tags?: string[];
}

/** One keyset page of the shared library; `next_cursor` is `null` on the last page. */
export interface SharedPromptLibrary {
  prompts: SummaryPrompt[];
  limit: number;
  next_cursor: string | null;
  has_next: boolean;
  available_tags: string[];
}

export interface SummaryPromptUpdate {
  name?: string;
  description?: string;
  prompt_text?: string;
  content_type?: string;
  is_active?: boolean;
  tags?: string[];
}

/** One keyset page of prompts; `next_cursor` is `null` on the last page. */
export interface SummaryPromptList {
  prompts: SummaryPrompt[];
  limit: number;
  next_cursor: string | null;
  has_next: boolean;
}

export interface ActivePromptResponse {
  active_prompt_id: string | null; // UUID
  active_prompt: SummaryPrompt | null;
}

export interface ActivePromptSelection {
  prompt_id: string; // UUID
}

export class PromptsApi {
  private static readonly BASE_PATH = '/prompts';

  /**
   * Get all prompts with filtering options
   */
  static async getPrompts(
    params: {
      include_system?: boolean;
      include_user?: boolean;
      limit?: number;
      content_type?: string;
      /** The previous page's `next_cursor`; omit for the first page. */
      cursor?: string;
    } = {}
  ): Promise<SummaryPromptList> {
    const queryParams = new URLSearchParams();
    if (params.cursor) queryParams.append('cursor', params.cursor);

    if (params.include_system !== undefined) {
      queryParams.append('include_system', params.include_system.toString());
    }
    if (params.include_user !== undefined) {
      queryParams.append('include_user', params.include_user.toString());
    }
    if (params.limit !== undefined) {
      queryParams.append('limit', params.limit.toString());
    }
    if (params.content_type) {
      queryParams.append('content_type', params.content_type);
    }

    const response = await axiosInstance.get(`${this.BASE_PATH}?${queryParams.toString()}`);
    return response.data;
  }

  /** Every prompt matching the filters, walking the keyset pages (`getPrompts` is one page). */
  static async getAllPrompts(
    params: { include_system?: boolean; include_user?: boolean; content_type?: string } = {}
  ): Promise<SummaryPrompt[]> {
    return fetchAllPages(async (cursor) => {
      const page = await this.getPrompts({ ...params, limit: 1000, cursor: cursor ?? undefined });
      return { items: page.prompts, next_cursor: page.next_cursor };
    });
  }

  /**
   * Get currently active prompt
   */
  static async getActivePrompt(): Promise<ActivePromptResponse> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/active/current`);
    return response.data;
  }

  /**
   * Set active prompt
   */
  static async setActivePrompt(selection: ActivePromptSelection): Promise<void> {
    await axiosInstance.post(`${this.BASE_PATH}/active/set`, selection);
  }

  /**
   * Create a new prompt
   */
  static async createPrompt(prompt: SummaryPromptCreate): Promise<SummaryPrompt> {
    const response = await axiosInstance.post(`${this.BASE_PATH}`, prompt);
    return response.data;
  }

  /**
   * Update an existing prompt
   */
  static async updatePrompt(id: string, prompt: SummaryPromptUpdate): Promise<SummaryPrompt> {
    const response = await axiosInstance.put(`${this.BASE_PATH}/${id}`, prompt);
    return response.data;
  }

  /**
   * Delete a prompt
   */
  static async deletePrompt(id: string): Promise<void> {
    await axiosInstance.delete(`${this.BASE_PATH}/${id}`);
  }

  /**
   * Get a single prompt by ID
   */
  static async getPrompt(id: string): Promise<SummaryPrompt> {
    const response = await axiosInstance.get(`${this.BASE_PATH}/${id}`);
    return response.data;
  }

  /**
   * Get the shared prompt library with filtering
   */
  static async getSharedLibrary(params?: {
    content_type?: string;
    tags?: string;
    search?: string;
    sort_by?: string;
    /** The previous page's `next_cursor`; omit for the first page. */
    cursor?: string;
    limit?: number;
  }): Promise<SharedPromptLibrary> {
    const queryParams = new URLSearchParams();
    if (params?.content_type) queryParams.append('content_type', params.content_type);
    if (params?.tags) queryParams.append('tags', params.tags);
    if (params?.search) queryParams.append('search', params.search);
    if (params?.sort_by) queryParams.append('sort_by', params.sort_by);
    if (params?.cursor) queryParams.append('cursor', params.cursor);
    if (params?.limit !== undefined) queryParams.append('limit', params.limit.toString());

    const response = await axiosInstance.get(
      `${this.BASE_PATH}/shared/library?${queryParams.toString()}`
    );
    return response.data;
  }

  /**
   * Toggle sharing on a prompt
   */
  static async sharePrompt(promptId: string, isShared: boolean): Promise<SummaryPrompt> {
    const response = await axiosInstance.post(`${this.BASE_PATH}/shared/${promptId}/toggle`, {
      is_shared: isShared,
    });
    return response.data;
  }

  /**
   * Clone an accessible prompt (system / shared / own) into the user's own library
   */
  static async clonePrompt(sourceUuid: string): Promise<SummaryPrompt> {
    const response = await axiosInstance.post(`${this.BASE_PATH}/${sourceUuid}/clone`);
    return response.data;
  }
}
