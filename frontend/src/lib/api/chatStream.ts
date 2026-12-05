/**
 * SSE client for streaming chat replies (issue #52).
 *
 * Uses **fetch + ReadableStream, deliberately not EventSource**:
 *  - the message body is POSTed, so prompts never land in URLs or access logs;
 *  - `AbortController` gives us a real stop-generation control;
 *  - EventSource auto-reconnects, which here would silently re-trigger a whole
 *    (billed) generation.
 *
 * Raw fetch bypasses the axios interceptors, so auth headers come from the same
 * `getAuthHeaders` helper the interceptor uses, and the 401 retry is handled
 * explicitly below.
 */

import { parseRetryAfter } from '$lib/utils/retryAfter';
import { getAuthHeaders } from '$lib/axios';
import { refreshSession } from '$lib/auth/sessionRefresh';
import { isCloudEdition } from '$lib/edition';
import type { ChatErrorCode, ChatStreamEvent, SendMessageRequest } from '$lib/types/chat';

/** Watchdog: no bytes at all for this long means the stream is wedged. */
const INACTIVITY_TIMEOUT_MS = 120_000;

/**
 * Incremental SSE frame parser.
 *
 * Exported as a pure function so it can be unit-tested against chunk splits
 * that a real network produces — frames arriving mid-line, `\r\n` endings,
 * multi-line `data:` payloads, and unknown event types from a newer server.
 */
export function createSseParser(onEvent: (event: ChatStreamEvent) => void) {
  let buffer = '';

  function flushFrame(frame: string): void {
    let eventName = 'message';
    const dataLines: string[] = [];

    for (const rawLine of frame.split(/\r?\n/)) {
      if (!rawLine || rawLine.startsWith(':')) continue; // blank or keepalive comment
      if (rawLine.startsWith('event:')) {
        eventName = rawLine.slice(6).trim();
      } else if (rawLine.startsWith('data:')) {
        dataLines.push(rawLine.slice(5).trimStart());
      }
    }

    if (dataLines.length === 0) return;

    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(dataLines.join('\n'));
    } catch {
      // A malformed frame must not kill the stream.
      return;
    }

    // Forward-compatible: an unknown event from a newer backend is ignored
    // rather than treated as an error.
    const known = [
      'start',
      'status',
      'sources',
      'warning',
      'trace',
      'delta',
      'reasoning',
      'usage',
      'done',
      'error',
    ];
    if (!known.includes(eventName)) return;

    onEvent({ type: eventName, ...payload } as ChatStreamEvent);
  }

  return {
    push(chunk: string): void {
      buffer += chunk;
      // Frames are separated by a blank line; handle both LF and CRLF.
      let separator = buffer.search(/\r?\n\r?\n/);
      while (separator !== -1) {
        const frame = buffer.slice(0, separator);
        const match = buffer.slice(separator).match(/^\r?\n\r?\n/);
        buffer = buffer.slice(separator + (match ? match[0].length : 2));
        flushFrame(frame);
        separator = buffer.search(/\r?\n\r?\n/);
      }
    },
    /** Flush a trailing frame that arrived without its blank-line terminator. */
    end(): void {
      if (buffer.trim()) {
        flushFrame(buffer);
        buffer = '';
      }
    },
  };
}

async function postStream(url: string, body: unknown, signal: AbortSignal): Promise<Response> {
  return fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(await getAuthHeaders('post')),
    },
    credentials: 'same-origin',
    body: JSON.stringify(body ?? {}),
    signal,
  });
}

async function readStream(
  response: Response,
  onEvent: (event: ChatStreamEvent) => void,
  signal: AbortSignal
): Promise<void> {
  const reader = response.body?.getReader();
  if (!reader) throw new Error('Streaming is not supported by this browser.');

  const decoder = new TextDecoder();

  // Every stream must end with a `done` or `error` frame. Anything else — the
  // inactivity watchdog firing, a proxy idle-close, a worker restart — exits the
  // read loop CLEANLY (reader.cancel() resolves the pending read with
  // {done:true}), so without this flag the caller would see a successful return
  // and leave the composer stuck showing "Stop" forever.
  let sawTerminal = false;
  const parser = createSseParser((event) => {
    if (event.type === 'done' || event.type === 'error') sawTerminal = true;
    onEvent(event);
  });

  let watchdog: ReturnType<typeof setTimeout> | undefined;
  const resetWatchdog = () => {
    if (watchdog) clearTimeout(watchdog);
    watchdog = setTimeout(() => {
      // A hung stream must not wedge the composer forever.
      reader.cancel().catch(() => undefined);
    }, INACTIVITY_TIMEOUT_MS);
  };

  const onAbort = () => void reader.cancel().catch(() => undefined);
  signal.addEventListener('abort', onAbort);

  try {
    resetWatchdog();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      resetWatchdog();
      parser.push(decoder.decode(value, { stream: true }));
    }
    parser.push(decoder.decode());
    parser.end();

    if (!sawTerminal) {
      if (signal.aborted) {
        // Stop was pressed and the cancel raced the body teardown; surface it as
        // an abort so the caller keeps the partial answer.
        const aborted = new Error('Stream aborted');
        aborted.name = 'AbortError';
        throw aborted;
      }
      throw new Error('Stream ended without a completion frame');
    }
  } finally {
    if (watchdog) clearTimeout(watchdog);
    signal.removeEventListener('abort', onAbort);
    reader.releaseLock?.();
  }
}

// The human message and the coded detail of an error response body; either may be absent.
async function readErrorBody(
  response: Response
): Promise<{ message: string; detailCode: string | null }> {
  let message = `Request failed (${response.status})`;
  let detailCode: string | null = null;
  try {
    const body = await response.json();
    const detail = body?.detail;
    if (detail && typeof detail === 'object') {
      // Coded errors carry `{code, message}`; String(detail) would be "[object Object]".
      if (typeof detail.code === 'string') detailCode = detail.code;
      if (typeof detail.message === 'string') message = detail.message;
    } else if (detail) {
      message = String(detail);
    }
  } catch {
    // Non-JSON error body — keep the status-based message.
  }
  return { message, detailCode };
}

function errorCodeFor(status: number, message: string, detailCode: string | null): ChatErrorCode {
  if (status === 402) return 'quota_exceeded';
  if (status === 429) return 'rate_limited';
  if (status === 409 && detailCode === 'chat_scope_unavailable') return 'chat_scope_unavailable';
  if (status === 503) return 'provider_unavailable';
  if (status === 400 && detailCode === 'llm_config_unusable') return 'llm_config_unusable';
  if (status === 400 && /llm/i.test(message)) return 'llm_unconfigured';
  return 'provider_error';
}

async function errorFromResponse(response: Response): Promise<ChatStreamEvent> {
  const { message, detailCode } = await readErrorBody(response);
  const code = errorCodeFor(response.status, message, detailCode);
  if (response.status === 429) {
    const retryAfter = parseRetryAfter(response.headers?.get?.('Retry-After'));
    return { type: 'error', code, message, ...(retryAfter !== null && { retryAfter }) };
  }
  return { type: 'error', code, message };
}

async function streamPost(
  url: string,
  body: unknown,
  onEvent: (event: ChatStreamEvent) => void,
  signal: AbortSignal
): Promise<void> {
  let response = await postStream(url, body, signal);

  // Raw fetch misses the axios 401 handling; retry once by hand so a token that
  // expired mid-session doesn't drop the user out of a conversation.
  if (response.status === 401) {
    try {
      // External auth has no cookie refresh endpoint: the retry itself mints a
      // fresh bearer through getAuthHeaders. Local auth refreshes the cookie first.
      if (!isCloudEdition) await refreshSession();
      response = await postStream(url, body, signal);
    } catch {
      // Fall through: the second 401 below hands off to the normal auth flow.
    }
  }

  if (!response.ok) {
    onEvent(await errorFromResponse(response));
    return;
  }

  await readStream(response, onEvent, signal);
}

/**
 * Send a message and stream the assistant's reply.
 *
 * Resolves when the stream ends (including on an in-band `error` frame). Aborts
 * surface as an `AbortError` rejection so the caller can distinguish a user stop
 * from a failure.
 */
export async function streamChatMessage(
  conversationUuid: string,
  payload: SendMessageRequest,
  onEvent: (event: ChatStreamEvent) => void,
  signal: AbortSignal
): Promise<void> {
  await streamPost(
    `/api/chat/conversations/${encodeURIComponent(conversationUuid)}/messages`,
    payload,
    onEvent,
    signal
  );
}

/**
 * Rewrite an earlier question and stream a fresh answer from that point.
 *
 * The server supersedes the edited turn and everything after it, so the reply
 * is generated against the corrected question with the later (now invalid)
 * exchanges excluded from history.
 */
export async function streamEditMessage(
  conversationUuid: string,
  messageUuid: string,
  content: string,
  onEvent: (event: ChatStreamEvent) => void,
  signal: AbortSignal
): Promise<void> {
  await streamPost(
    `/api/chat/conversations/${encodeURIComponent(conversationUuid)}/messages/` +
      `${encodeURIComponent(messageUuid)}/edit`,
    { content },
    onEvent,
    signal
  );
}

/** Re-answer the last question in a conversation, streaming the new reply. */
export async function streamRegenerate(
  conversationUuid: string,
  onEvent: (event: ChatStreamEvent) => void,
  signal: AbortSignal
): Promise<void> {
  await streamPost(
    `/api/chat/conversations/${encodeURIComponent(conversationUuid)}/regenerate`,
    {},
    onEvent,
    signal
  );
}
