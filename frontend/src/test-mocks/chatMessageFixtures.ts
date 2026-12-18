/** An assistant chat message and the "open the details panel" step, shared by the chat message suites. */
import type { ChatMessage } from '$lib/types/chat';

export function assistantMessage(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return {
    uuid: 'assistant-1',
    role: 'assistant',
    content: 'The team shipped on Tuesday.',
    status: 'complete',
    ...overrides,
  };
}

/** Clicks the message's metadata toggle and waits one macrotask for the panel to render. */
export async function expandPanel(getByTestId: (id: string) => HTMLElement) {
  const toggle = getByTestId('chat-meta-toggle');
  toggle.dispatchEvent(new MouseEvent('click', { bubbles: true }));
  await new Promise((r) => setTimeout(r, 0));
}
