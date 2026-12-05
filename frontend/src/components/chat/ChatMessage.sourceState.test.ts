/**
 * #1213 — how an answer reads once a recording it drew on was destroyed.
 *
 * `source_deleted` (ordinary delete): the text stays, with a mark. `withdrawn` (GDPR erasure, or a
 * takedown hidden at read time): the server sends no text, and the UI must show a placeholder
 * instead of an empty bubble that reads as a stalled answer.
 */
import { describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/svelte';

vi.mock('$stores/locale', () => ({
  t: {
    subscribe: (run: (value: (key: string, opts?: Record<string, unknown>) => string) => void) => (
      run((k, opts) => (opts ? `${k}:${JSON.stringify(opts)}` : k)), () => {}
    ),
  },
  locale: { subscribe: (run: (value: string) => void) => (run('en'), () => {}) },
}));

import ChatMessage from './ChatMessage.svelte';
import type { ChatMessage as ChatMessageType } from '$lib/types/chat';

function assistant(overrides: Partial<ChatMessageType> = {}): ChatMessageType {
  return {
    uuid: 'a1',
    role: 'assistant',
    content: 'The team shipped on Tuesday.',
    status: 'complete',
    ...overrides,
  };
}

describe('ChatMessage — source state (#1213)', () => {
  it('keeps the text and adds a mark when the source was deleted', () => {
    const { getByTestId, queryByTestId, container } = render(ChatMessage, {
      props: { message: assistant({ source_state: 'source_deleted' }) },
    });

    expect(getByTestId('chat-source-deleted').textContent).toContain('chat.message.sourceDeleted');
    expect(queryByTestId('chat-source-withdrawn')).toBeNull();
    expect(container.textContent).toContain('The team shipped on Tuesday.');
  });

  it('shows a placeholder, no text and no copy button when the answer was withdrawn', () => {
    const { getByTestId, queryByTestId, queryByLabelText } = render(ChatMessage, {
      props: { message: assistant({ content: '', source_state: 'withdrawn' }) },
    });

    expect(getByTestId('chat-source-withdrawn').textContent).toContain(
      'chat.message.sourceWithdrawn'
    );
    expect(queryByTestId('chat-source-deleted')).toBeNull();
    expect(queryByLabelText('chat.message.copy')).toBeNull();
  });

  it('is silent for an ordinary answer', () => {
    const { queryByTestId } = render(ChatMessage, { props: { message: assistant() } });
    expect(queryByTestId('chat-source-deleted')).toBeNull();
    expect(queryByTestId('chat-source-withdrawn')).toBeNull();
  });

  it('does not mark a user message', () => {
    const { queryByTestId } = render(ChatMessage, {
      props: {
        message: assistant({ role: 'user', source_state: 'source_deleted' }),
      },
    });
    expect(queryByTestId('chat-source-deleted')).toBeNull();
  });
});
