/** #1213 — the 409 a turn gets when every recording its scope names was destroyed. */
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('$lib/edition', () => ({ isCloudEdition: false }));
vi.mock('$lib/cloud', () => ({ getSessionToken: vi.fn() }));

import { streamChatMessage } from './chatStream';
import type { ChatStreamEvent } from '$lib/types/chat';

afterEach(() => vi.unstubAllGlobals());

describe('streamChatMessage: chat_scope_unavailable', () => {
  it('maps the coded 409 to its own error code', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({
          detail: {
            code: 'chat_scope_unavailable',
            message: 'No recording is available any more.',
          },
        }),
      })
    );
    const events: ChatStreamEvent[] = [];
    await streamChatMessage(
      'c',
      { content: 'hi' },
      (e) => events.push(e),
      new AbortController().signal
    );

    expect(events[0]).toEqual({
      type: 'error',
      code: 'chat_scope_unavailable',
      message: 'No recording is available any more.',
    });
  });

  it('keeps any other 409 a generic provider error', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({ detail: 'Conflict' }),
      })
    );
    const events: ChatStreamEvent[] = [];
    await streamChatMessage(
      'c',
      { content: 'hi' },
      (e) => events.push(e),
      new AbortController().signal
    );

    expect(events[0]).toMatchObject({ code: 'provider_error' });
  });
});
