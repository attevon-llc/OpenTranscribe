/**
 * The chat sidebar pages by keyset cursor (`GET /chat/conversations`): each load continues from
 * the previous page's `next_cursor`, a thread that moved to the top meanwhile is never listed
 * twice, and once the last page is loaded nothing more is fetched.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { get, writable } from 'svelte/store';

const api = vi.hoisted(() => ({
  listConversations: vi.fn(),
  listAllMessages: vi.fn(),
  getConversation: vi.fn(),
}));
vi.mock('$lib/api/chatApi', () => api);
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$app/paths', () => ({ resolve: (p: string) => p }));

import { initialState, type ChatState } from './chatState';
import { createConversationActions } from './conversationActions';

const conv = (uuid: string) => ({ uuid, title: uuid }) as never;

function actions() {
  const store = writable<ChatState>({ ...initialState });
  const session = {
    controller: null,
    pendingContext: null,
    pendingProject: null,
    selfCreated: new Set<string>(),
  };
  return { store, ...createConversationActions({ store, session }) };
}

beforeEach(() => vi.clearAllMocks());

describe('loadConversations (keyset)', () => {
  it('continues from the cursor, drops a thread already listed, and stops after the last page', async () => {
    api.listConversations
      .mockResolvedValueOnce({
        conversations: [conv('a'), conv('b')],
        limit: 30,
        next_cursor: 'c2',
      })
      .mockResolvedValueOnce({
        conversations: [conv('b'), conv('c')],
        limit: 30,
        next_cursor: null,
      });
    const { store, loadConversations } = actions();

    await loadConversations(true);
    await loadConversations();
    await loadConversations();

    expect(api.listConversations).toHaveBeenCalledTimes(2);
    expect(api.listConversations.mock.calls[0]?.[0].cursor).toBeUndefined();
    expect(api.listConversations.mock.calls[1]?.[0].cursor).toBe('c2');
    const state = get(store);
    expect(state.conversations.map((c) => c.uuid)).toEqual(['a', 'b', 'c']);
    expect(state.conversationsCursor).toBeNull();
  });

  it('a reset starts again from the first page', async () => {
    api.listConversations.mockResolvedValue({
      conversations: [conv('a')],
      limit: 30,
      next_cursor: 'c2',
    });
    const { store, loadConversations } = actions();
    await loadConversations(true);
    await loadConversations(true);
    expect(api.listConversations.mock.calls[1]?.[0].cursor).toBeUndefined();
    expect(get(store).conversations.map((c) => c.uuid)).toEqual(['a']);
  });
});

describe('openConversation', () => {
  it('reads the whole thread, every page, and hides superseded turns', async () => {
    api.listAllMessages.mockResolvedValue([
      { uuid: 'm1', status: 'complete' },
      { uuid: 'm2', status: 'superseded' },
    ]);
    api.getConversation.mockResolvedValue({ uuid: 'x', scope: {}, use_context: true });
    const { store, openConversation } = actions();

    await openConversation('x');

    expect(api.listAllMessages).toHaveBeenCalledWith('x');
    expect(get(store).messages.map((m) => m.uuid)).toEqual(['m1']);
  });
});
