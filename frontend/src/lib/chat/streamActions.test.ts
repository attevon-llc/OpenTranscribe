/**
 * Sending, editing, regenerating and stopping a chat turn, driven directly against the store
 * context (the reducer's frame handling has its own suites). The rules pinned here: one stream
 * at a time, an optimistic turn appears at once, the first send in a blank composer creates the
 * conversation and moves the URL onto it, an abort is a cancel (not an error), a failed request
 * marks the turn failed, and Stop tells the server only for a message the server knows.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { get, writable } from 'svelte/store';

const api = vi.hoisted(() => ({ createConversation: vi.fn(), cancelMessage: vi.fn() }));
vi.mock('$lib/api/chatApi', () => api);
const stream = vi.hoisted(() => ({
  streamChatMessage: vi.fn(),
  streamEditMessage: vi.fn(),
  streamRegenerate: vi.fn(),
}));
vi.mock('$lib/api/chatStream', () => stream);

import { createStreamActions } from './streamActions';
import { initialState, type ChatSession, type ChatState } from './chatState';
import { gotoCalls } from '$testMocks/app-navigation';
import type { ChatMessage, ChatStreamEvent } from '$lib/types/chat';
import { defined } from '$testMocks/defined';

type OnEvent = (e: ChatStreamEvent) => void;

function setup(over: Partial<ChatState> = {}) {
  const store = writable<ChatState>({ ...initialState, ...over });
  const session: ChatSession = {
    controller: null,
    pendingContext: null,
    pendingProject: null,
    selfCreated: new Set(),
  };
  return { store, session, actions: createStreamActions({ store, session }) };
}

const msg = (over: Partial<ChatMessage>): ChatMessage =>
  ({ uuid: 'm', role: 'user', content: 'c', status: 'complete', ...over }) as ChatMessage;

const START: ChatStreamEvent = {
  type: 'start',
  conversation_uuid: 'conv-1',
  user_message_uuid: 'srv-user',
  assistant_message_uuid: 'srv-assistant',
};

beforeEach(() => {
  vi.clearAllMocks();
  gotoCalls.length = 0;
  api.cancelMessage.mockResolvedValue(undefined);
  api.createConversation.mockResolvedValue({ uuid: 'conv-1', title: '', scope: {} });
  stream.streamChatMessage.mockResolvedValue(undefined);
  stream.streamEditMessage.mockResolvedValue(undefined);
  stream.streamRegenerate.mockResolvedValue(undefined);
});

describe('sendMessage', () => {
  it('ignores blank text and sends nothing', async () => {
    const { actions, store } = setup({ activeConversationId: 'c1' });

    await actions.sendMessage('   ');

    expect(stream.streamChatMessage).not.toHaveBeenCalled();
    expect(get(store).messages).toEqual([]);
  });

  it('sends the trimmed text with the search mode to the active conversation', async () => {
    const { actions } = setup({ activeConversationId: 'c1' });

    await actions.sendMessage('  hello  ', 'hybrid' as never);

    expect(stream.streamChatMessage).toHaveBeenCalledTimes(1);
    const [uuid, payload] = defined(stream.streamChatMessage.mock.calls[0]);
    expect(uuid).toBe('c1');
    expect(payload).toEqual({ content: 'hello', search_mode: 'hybrid' });
    expect(api.createConversation).not.toHaveBeenCalled();
  });

  it('shows the optimistic user turn and a streaming placeholder before the first frame', async () => {
    const { actions, store } = setup({ activeConversationId: 'c1' });
    let during: ChatMessage[] = [];
    stream.streamChatMessage.mockImplementation(async () => {
      during = get(store).messages;
    });

    await actions.sendMessage('hi');

    expect(during.map((m) => [m.role, m.content, m.pending])).toEqual([
      ['user', 'hi', true],
      ['assistant', '', true],
    ]);
    expect(get(store).streamingMessageId).toBeNull();
  });

  it('refuses a second send while one is in flight', async () => {
    const { actions } = setup({ activeConversationId: 'c1', streamStatus: 'streaming' });

    await actions.sendMessage('again');

    expect(stream.streamChatMessage).not.toHaveBeenCalled();
  });

  it('creates the conversation on the first send, moves the URL onto it and remembers it as self-created', async () => {
    const { actions, store, session } = setup({ draftSettings: { tone: 'x' } as never });
    session.pendingProject = 'proj-1';

    await actions.sendMessage('first');

    expect(api.createConversation).toHaveBeenCalledWith(
      expect.objectContaining({
        project_uuid: 'proj-1',
        settings: expect.objectContaining({ tone: 'x', use_context: true }),
      })
    );
    expect(get(store).activeConversationId).toBe('conv-1');
    expect(session.selfCreated.has('conv-1')).toBe(true);
    expect(session.pendingProject).toBeNull();
    expect(gotoCalls.some((u) => u.includes('conv-1'))).toBe(true);
    expect(defined(stream.streamChatMessage.mock.calls[0])[0]).toBe('conv-1');
  });

  it('a failed conversation create ends in the error state and sends no message', async () => {
    api.createConversation.mockRejectedValue(new Error('down'));
    const { actions, store } = setup();

    await actions.sendMessage('first');

    expect(get(store).error).toBe('send');
    expect(get(store).streamStatus).toBe('error');
    expect(stream.streamChatMessage).not.toHaveBeenCalled();
  });

  it('applies the frames the stream delivers and reaches done', async () => {
    const { actions, store } = setup({ activeConversationId: 'c1' });
    stream.streamChatMessage.mockImplementation(
      async (_u: string, _p: unknown, onEvent: OnEvent) => {
        onEvent(START);
        onEvent({ type: 'delta', text: 'Hello' });
      }
    );

    await actions.sendMessage('hi');

    const last = get(store).messages.at(-1)!;
    expect(last.role).toBe('assistant');
    expect(last.content).toContain('Hello');
    expect(get(store).streamStatus).toBe('streaming');
  });

  it('an abort marks the turn cancelled, not failed', async () => {
    const { actions, store } = setup({ activeConversationId: 'c1' });
    stream.streamChatMessage.mockRejectedValue(
      Object.assign(new Error('x'), { name: 'AbortError' })
    );

    await actions.sendMessage('hi');

    expect(get(store).streamStatus).toBe('aborted');
    expect(get(store).error).toBeNull();
    expect(get(store).messages.at(-1)!.status).toBe('cancelled');
  });

  it('any other failure marks the turn failed and records the send error', async () => {
    const { actions, store } = setup({ activeConversationId: 'c1' });
    stream.streamChatMessage.mockRejectedValue(new Error('network'));

    await actions.sendMessage('hi');

    expect(get(store).streamStatus).toBe('error');
    expect(get(store).error).toBe('send');
    expect(get(store).messages.at(-1)!.status).toBe('error');
  });
});

describe('editMessage', () => {
  const base = () => [
    msg({ uuid: 'u1', content: 'first' }),
    msg({ uuid: 'a1', role: 'assistant', content: 'answer 1' }),
    msg({ uuid: 'u2', content: 'second' }),
    msg({ uuid: 'a2', role: 'assistant', content: 'answer 2' }),
  ];

  it('rewrites the question and drops every turn after it', async () => {
    const { actions, store } = setup({ activeConversationId: 'c1', messages: base() });
    let during: ChatMessage[] = [];
    stream.streamEditMessage.mockImplementation(async () => {
      during = get(store).messages;
    });

    await actions.editMessage('u1', '  reworded ');

    expect(during.map((m) => m.uuid).slice(0, 1)).toEqual(['u1']);
    expect(during).toHaveLength(2);
    expect(during[0]!.content).toBe('reworded');
    expect(during[1]!.role).toBe('assistant');
    expect(defined(stream.streamEditMessage.mock.calls[0]).slice(0, 3)).toEqual([
      'c1',
      'u1',
      'reworded',
    ]);
  });

  it('does nothing for an empty edit, an unknown message or while streaming', async () => {
    const empty = setup({ activeConversationId: 'c1', messages: base() });
    await empty.actions.editMessage('u1', '  ');
    const unknown = setup({ activeConversationId: 'c1', messages: base() });
    await unknown.actions.editMessage('nope', 'x');
    const busy = setup({ activeConversationId: 'c1', messages: base(), streamStatus: 'streaming' });
    await busy.actions.editMessage('u1', 'x');
    const noConversation = setup({ messages: base() });
    await noConversation.actions.editMessage('u1', 'x');

    expect(stream.streamEditMessage).not.toHaveBeenCalled();
    expect(get(empty.store).messages).toHaveLength(4);
  });
});

describe('regenerate', () => {
  it('drops the last answer and streams a new one into a placeholder', async () => {
    const { actions, store } = setup({
      activeConversationId: 'c1',
      messages: [msg({ uuid: 'u1' }), msg({ uuid: 'a1', role: 'assistant' })],
    });
    let during: ChatMessage[] = [];
    stream.streamRegenerate.mockImplementation(async () => {
      during = get(store).messages;
    });

    await actions.regenerate();

    expect(during.map((m) => m.uuid)[0]).toBe('u1');
    expect(during).toHaveLength(2);
    expect(during.some((m) => m.uuid === 'a1')).toBe(false);
    expect(defined(stream.streamRegenerate.mock.calls[0])[0]).toBe('c1');
  });

  it('does nothing without a conversation or while streaming', async () => {
    await setup().actions.regenerate();
    await setup({ activeConversationId: 'c1', streamStatus: 'submitting' }).actions.regenerate();

    expect(stream.streamRegenerate).not.toHaveBeenCalled();
  });
});

describe('stopGeneration', () => {
  it('aborts the request and tells the server about a server-known message', () => {
    const { actions, session } = setup({ streamingMessageId: 'srv-assistant' });
    session.controller = new AbortController();

    actions.stopGeneration();

    expect(session.controller.signal.aborted).toBe(true);
    expect(api.cancelMessage).toHaveBeenCalledWith('srv-assistant');
  });

  it('does not call the server for a local placeholder id', () => {
    const { actions, session } = setup({ streamingMessageId: 'local-assistant-1' });
    session.controller = new AbortController();

    actions.stopGeneration();

    expect(session.controller.signal.aborted).toBe(true);
    expect(api.cancelMessage).not.toHaveBeenCalled();
  });

  it('swallows a failed server cancel and still aborts the request', async () => {
    api.cancelMessage.mockRejectedValue(new Error('gone'));
    const { actions, session } = setup({ streamingMessageId: 'srv-assistant' });
    session.controller = new AbortController();

    actions.stopGeneration();
    await Promise.resolve();

    expect(api.cancelMessage).toHaveBeenCalledWith('srv-assistant');
    expect(session.controller.signal.aborted).toBe(true);
  });

  it('is harmless when nothing is streaming: no abort, no server call', () => {
    const { actions, session, store } = setup();
    const before = get(store);

    actions.stopGeneration();

    expect(session.controller).toBeNull();
    expect(api.cancelMessage).not.toHaveBeenCalled();
    expect(get(store)).toEqual(before);
  });
});
