import { describe, it, expect, vi, beforeEach } from 'vitest';

/**
 * `chatApi` is ~22 mostly-thin CRUD wrappers around `axiosInstance`. This
 * file focuses on `exportConversation`, the one function with real parsing
 * logic (a content-disposition regex with a filename fallback), plus a
 * representative slice of the CRUD surface for request-shape coverage.
 */
const mockInstance = vi.hoisted(() => ({
  delete: vi.fn(),
  get: vi.fn(),
  patch: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
}));
vi.mock('$lib/axios', async () =>
  (await import('$testMocks/serviceMocks')).axiosModuleWith(mockInstance)
);
import {
  createConversation,
  createProject,
  deleteConversation,
  estimateContext,
  exportConversation,
  listConversations,
  listAllMessages,
  listMessages,
} from './chatApi';

const UUID = '11111111-1111-1111-1111-111111111111';

beforeEach(() => {
  vi.clearAllMocks();
  for (const verb of Object.values(mockInstance)) verb.mockResolvedValue({ data: {} });
});

describe('exportConversation', () => {
  it('parses a quoted content-disposition filename', async () => {
    const blob = new Blob(['# hi']);
    mockInstance.get.mockResolvedValue({
      data: blob,
      headers: { 'content-disposition': 'attachment; filename="my-chat.md"' },
    });
    const result = await exportConversation(UUID);
    expect(mockInstance.get).toHaveBeenCalledWith(`/chat/conversations/${UUID}/export`, {
      params: { format: 'markdown' },
      responseType: 'blob',
    });
    expect(result).toEqual({ blob, filename: 'my-chat.md' });
  });

  it('parses an unquoted content-disposition filename', async () => {
    const blob = new Blob(['{}']);
    mockInstance.get.mockResolvedValue({
      data: blob,
      headers: { 'content-disposition': 'attachment; filename=my-chat.json' },
    });
    const result = await exportConversation(UUID, 'json');
    expect(result).toEqual({ blob, filename: 'my-chat.json' });
  });

  it('falls back to a generated filename when the header is missing', async () => {
    const blob = new Blob(['# hi']);
    mockInstance.get.mockResolvedValue({ data: blob, headers: {} });
    const result = await exportConversation(UUID);
    expect(result).toEqual({ blob, filename: 'conversation.md' });
  });

  it('falls back to a json-extension filename when the header is missing and format is json', async () => {
    const blob = new Blob(['{}']);
    mockInstance.get.mockResolvedValue({ data: blob, headers: {} });
    const result = await exportConversation(UUID, 'json');
    expect(result).toEqual({ blob, filename: 'conversation.json' });
  });

  it('falls back when the header value is present but malformed', async () => {
    const blob = new Blob(['# hi']);
    mockInstance.get.mockResolvedValue({
      data: blob,
      headers: { 'content-disposition': 'attachment' }, // no filename at all
    });
    const result = await exportConversation(UUID);
    expect(result).toEqual({ blob, filename: 'conversation.md' });
  });
});

describe('representative CRUD calls', () => {
  it('lists conversations with the given query params', async () => {
    mockInstance.get.mockResolvedValue({
      data: { conversations: [], limit: 20, next_cursor: null },
    });
    const result = await listConversations({ limit: 20, cursor: 'c2', archived: false });
    expect(mockInstance.get).toHaveBeenCalledWith('/chat/conversations', {
      params: { limit: 20, cursor: 'c2', archived: false },
    });
    expect(result.next_cursor).toBeNull();
  });

  it('creates a conversation by posting the payload', async () => {
    const payload = { title: 'New chat' };
    mockInstance.post.mockResolvedValue({ data: { uuid: UUID, title: 'New chat' } });
    const result = await createConversation(payload);
    expect(mockInstance.post).toHaveBeenCalledWith('/chat/conversations', payload);
    expect(result.uuid).toBe(UUID);
  });

  it('deletes a conversation by uuid, url-encoded, and resolves', async () => {
    await expect(deleteConversation('a/b')).resolves.toBeUndefined();
    expect(mockInstance.delete).toHaveBeenCalledWith('/chat/conversations/a%2Fb');
  });

  it('lists messages for a conversation with keyset params', async () => {
    mockInstance.get.mockResolvedValue({
      data: { messages: [{ uuid: UUID, role: 'user' }], limit: 50, next_cursor: null },
    });
    const result = await listMessages(UUID, { limit: 50, cursor: 'c1' });
    expect(mockInstance.get).toHaveBeenCalledWith(`/chat/conversations/${UUID}/messages`, {
      params: { limit: 50, cursor: 'c1' },
    });
    expect(result.messages).toHaveLength(1);
  });

  it('reads the whole thread, page after page, never cutting a long one at one page', async () => {
    mockInstance.get
      .mockResolvedValueOnce({
        data: { messages: [{ uuid: 'm1' }], limit: 500, next_cursor: 'c1' },
      })
      .mockResolvedValueOnce({
        data: { messages: [{ uuid: 'm2' }], limit: 500, next_cursor: null },
      });
    const messages = await listAllMessages(UUID);
    expect(messages.map((m) => m.uuid)).toEqual(['m1', 'm2']);
    expect(mockInstance.get.mock.calls.map(([, o]) => o.params)).toEqual([
      { limit: 500, cursor: undefined },
      { limit: 500, cursor: 'c1' },
    ]);
  });

  it('creates a project by posting the payload', async () => {
    const payload = { name: 'Project X' };
    mockInstance.post.mockResolvedValue({ data: { uuid: UUID, name: 'Project X' } });
    const result = await createProject(payload);
    expect(mockInstance.post).toHaveBeenCalledWith('/chat/projects', payload);
    expect(result.name).toBe('Project X');
  });
});

describe('estimateContext', () => {
  const scope = { file_uuids: [], collection_uuids: [], tag_names: [], speakers: [] };

  it("measures against the conversation's pinned model (#1364)", async () => {
    const estimate = { context_window: 200_000, warning_level: 'ok' };
    mockInstance.post.mockResolvedValue({ data: estimate });
    expect(await estimateContext(scope, UUID)).toEqual(estimate);
    expect(mockInstance.post).toHaveBeenCalledWith('/chat/context/estimate', scope, {
      params: { llm_config_uuid: UUID },
    });
  });

  it('sends no model when none is pinned, so the account default applies', async () => {
    const estimate = { context_window: 8192, warning_level: 'ok' };
    mockInstance.post.mockResolvedValue({ data: estimate });
    expect(await estimateContext(scope)).toEqual(estimate);
    expect(mockInstance.post).toHaveBeenCalledWith('/chat/context/estimate', scope, {
      params: undefined,
    });
  });
});
