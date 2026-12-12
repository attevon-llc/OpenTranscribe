/**
 * Typed API client for RAG chat (issue #52).
 *
 * Mirrors the backend Pydantic schemas. Everything except the streaming send
 * goes through the shared axiosInstance (cookie auth, CSRF, 401 refresh); the
 * streaming send lives in `chatStream.ts` because it needs raw fetch to read a
 * ReadableStream.
 */

import axiosInstance from '$lib/axios';
import { fetchAllPages } from '$lib/paging/fetchAllPages';
import type {
  AnswerBudget,
  ChatAdminSettings,
  ChatMessage,
  ChatProjectDetail,
  ChatProjectList,
  ChatScope,
  ChatUserSettings,
  Conversation,
  ConversationList,
  ConversationSettings,
  ContextEstimate,
  MessageList,
} from '$lib/types/chat';

export interface ListConversationsParams {
  limit?: number;
  /** The previous page's `next_cursor`; omit for the first page. */
  cursor?: string;
  q?: string;
  archived?: boolean;
}

export async function listConversations(
  params: ListConversationsParams = {}
): Promise<ConversationList> {
  const { data } = await axiosInstance.get<ConversationList>('/chat/conversations', { params });
  return data;
}

export interface CreateConversationPayload {
  title?: string;
  scope?: ChatScope;
  llm_config_uuid?: string | null;
  settings?: ConversationSettings;
  /** Joining a project makes the chat inherit its scope and prompt layer. */
  project_uuid?: string | null;
}

export async function createConversation(
  payload: CreateConversationPayload = {}
): Promise<Conversation> {
  const { data } = await axiosInstance.post<Conversation>('/chat/conversations', payload);
  return data;
}

export async function getConversation(uuid: string): Promise<Conversation> {
  const { data } = await axiosInstance.get<Conversation>(
    `/chat/conversations/${encodeURIComponent(uuid)}`
  );
  return data;
}

export interface UpdateConversationPayload {
  title?: string;
  is_archived?: boolean;
  scope?: ChatScope;
  llm_config_uuid?: string | null;
  settings?: ConversationSettings;
}

export async function updateConversation(
  uuid: string,
  patch: UpdateConversationPayload
): Promise<Conversation> {
  const { data } = await axiosInstance.patch<Conversation>(
    `/chat/conversations/${encodeURIComponent(uuid)}`,
    patch
  );
  return data;
}

export async function deleteConversation(uuid: string): Promise<void> {
  await axiosInstance.delete(`/chat/conversations/${encodeURIComponent(uuid)}`);
}

export async function listMessages(
  uuid: string,
  params: { limit?: number; cursor?: string } = {}
): Promise<MessageList> {
  const { data } = await axiosInstance.get<MessageList>(
    `/chat/conversations/${encodeURIComponent(uuid)}/messages`,
    { params }
  );
  return data;
}

/** The whole thread, oldest first: every keyset page (a long thread is never cut at one page). */
export async function listAllMessages(uuid: string): Promise<ChatMessage[]> {
  return fetchAllPages(async (cursor) => {
    const page = await listMessages(uuid, { limit: 500, cursor: cursor ?? undefined });
    return { items: page.messages, next_cursor: page.next_cursor };
  });
}

/**
 * Ask the server to stop an in-flight generation.
 *
 * Belt-and-braces beside aborting the fetch: on a flaky connection the abort may
 * never reach the server, so this sets a flag the generator polls.
 */
export async function cancelMessage(messageUuid: string): Promise<void> {
  await axiosInstance.post(`/chat/messages/${encodeURIComponent(messageUuid)}/cancel`);
}

/**
 * Download a conversation as Markdown or JSON.
 *
 * Fetched as a blob and saved client-side rather than navigating to the URL:
 * the endpoint is cookie-authenticated and a plain link would lose the axios
 * auth/refresh handling.
 */
export async function exportConversation(
  uuid: string,
  format: 'markdown' | 'json' = 'markdown'
): Promise<{ blob: Blob; filename: string }> {
  const response = await axiosInstance.get(
    `/chat/conversations/${encodeURIComponent(uuid)}/export`,
    { params: { format }, responseType: 'blob' }
  );

  const disposition = String(response.headers?.['content-disposition'] ?? '');
  const match = disposition.match(/filename="?([^"]+)"?/);
  const filename = match?.[1] ?? `conversation.${format === 'json' ? 'json' : 'md'}`;
  return { blob: response.data as Blob, filename };
}

/** Estimate against the conversation's pinned model, or the account default when null. */
export async function estimateContext(
  scope: ChatScope,
  llmConfigUuid: string | null = null
): Promise<ContextEstimate> {
  const { data } = await axiosInstance.post<ContextEstimate>('/chat/context/estimate', scope, {
    params: llmConfigUuid ? { llm_config_uuid: llmConfigUuid } : undefined,
  });
  return data;
}

/** The reply budget for a pinned config, or the account default when null. */
export async function getAnswerBudget(llmConfigUuid: string | null): Promise<AnswerBudget> {
  const { data } = await axiosInstance.get<AnswerBudget>('/chat/answer-budget', {
    params: llmConfigUuid ? { llm_config_uuid: llmConfigUuid } : undefined,
  });
  return data;
}

// --- Settings ---------------------------------------------------------------

export async function getChatUserSettings(): Promise<ChatUserSettings> {
  const { data } = await axiosInstance.get<ChatUserSettings>('/user-settings/chat');
  return data;
}

export async function updateChatUserSettings(
  patch: Partial<ChatUserSettings>
): Promise<ChatUserSettings> {
  const { data } = await axiosInstance.put<ChatUserSettings>('/user-settings/chat', patch);
  return data;
}

export async function getChatAdminSettings(): Promise<ChatAdminSettings> {
  const { data } = await axiosInstance.get<ChatAdminSettings>('/admin/chat-settings');
  return data;
}

export async function updateChatAdminSettings(
  patch: Partial<ChatAdminSettings>
): Promise<ChatAdminSettings> {
  const { data } = await axiosInstance.put<ChatAdminSettings>('/admin/chat-settings', patch);
  return data;
}

// --- Projects (issue #360) -------------------------------------------------

export interface ProjectPayload {
  name?: string;
  description?: string | null;
  system_prompt?: string | null;
  scope?: ChatScope;
  llm_config_uuid?: string | null;
  is_archived?: boolean;
}

export async function listProjects(includeArchived = false): Promise<ChatProjectList> {
  const { data } = await axiosInstance.get<ChatProjectList>('/chat/projects', {
    params: { include_archived: includeArchived },
  });
  return data;
}

export async function getProject(uuid: string): Promise<ChatProjectDetail> {
  const { data } = await axiosInstance.get<ChatProjectDetail>(`/chat/projects/${uuid}`);
  return data;
}

export async function createProject(payload: ProjectPayload): Promise<ChatProjectDetail> {
  const { data } = await axiosInstance.post<ChatProjectDetail>('/chat/projects', payload);
  return data;
}

export async function updateProject(
  uuid: string,
  payload: ProjectPayload
): Promise<ChatProjectDetail> {
  const { data } = await axiosInstance.patch<ChatProjectDetail>(`/chat/projects/${uuid}`, payload);
  return data;
}

/** Deletes the project only — its conversations survive, ungrouped. */
export async function deleteProject(uuid: string): Promise<void> {
  await axiosInstance.delete(`/chat/projects/${uuid}`);
}
