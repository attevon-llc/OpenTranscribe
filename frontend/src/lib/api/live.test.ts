/**
 * `describeLiveFailure` is the one reader of a refused live call. Its wait hint comes from the
 * shared `Retry-After` parser, so the HTTP-date form and the value the axios interceptor already
 * parsed are both honoured, and an unusable header is "no hint", never `NaN`.
 */
import { describe, it, expect, vi } from 'vitest';
import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from 'axios';

vi.mock('$lib/axios');

import { describeLiveFailure } from './live';

function refused(status: number, headers: Record<string, string>, data: unknown = {}) {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig;
  return new AxiosError('refused', 'ERR_BAD_RESPONSE', config, null, {
    status,
    statusText: '',
    headers,
    config,
    data,
  });
}

describe('describeLiveFailure', () => {
  it('reads the status, the machine code and the delay-seconds wait', () => {
    const failure = describeLiveFailure(
      refused(503, { 'retry-after': '30' }, { detail: { code: 'no_slot', message: 'busy' } })
    );
    expect(failure).toEqual({ status: 503, code: 'no_slot', message: 'busy', retryAfterS: 30 });
  });

  it('reads the HTTP-date form of Retry-After', () => {
    const at = new Date(Date.now() + 90_000).toUTCString();
    const wait = describeLiveFailure(refused(503, { 'retry-after': at })).retryAfterS;
    expect(wait).toBeGreaterThan(80);
    expect(wait).toBeLessThanOrEqual(90);
  });

  it('uses the wait the axios interceptor already parsed', () => {
    const error = Object.assign(refused(429, {}), { retryAfterSeconds: 12 });
    expect(describeLiveFailure(error).retryAfterS).toBe(12);
  });

  it('gives no wait for a missing or unusable header, and nothing for a non-axios error', () => {
    expect(describeLiveFailure(refused(503, {})).retryAfterS).toBeNull();
    expect(describeLiveFailure(refused(503, { 'retry-after': 'soon' })).retryAfterS).toBeNull();
    expect(describeLiveFailure(new Error('x'))).toEqual({
      status: null,
      code: null,
      message: null,
      retryAfterS: null,
    });
  });
});
