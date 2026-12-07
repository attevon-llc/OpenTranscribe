import { describe, it, expect } from 'vitest';
import { testFailureFromError } from './llmTestOutcome';

describe('testFailureFromError', () => {
  it('is a network failure when the server never answered', () => {
    expect(testFailureFromError(new Error('Network Error'))).toEqual({ network: true });
  });
  it('names a blocked endpoint for the 400 the SSRF guard returns', () => {
    const out = testFailureFromError({ response: { status: 400, data: { detail: 'blocked' } } });
    expect(out).toEqual({
      network: false,
      result: {
        success: false,
        status: 'failed',
        message: 'blocked',
        reason_code: 'endpoint_blocked',
      },
    });
  });
  it('names rate limiting for a 429 from this server and unknown for anything else', () => {
    const limited = testFailureFromError({ response: { status: 429, data: {} } });
    expect(limited).toMatchObject({ result: { reason_code: 'rate_limited' } });
    const odd = testFailureFromError({ response: { status: 500, data: {} } });
    expect(odd).toMatchObject({ result: { reason_code: 'unknown' } });
  });
});
