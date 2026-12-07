/**
 * Turn a failed "Test connection" REQUEST (one that threw) into what the UI shows.
 *
 * A test that ran and failed is an ordinary 200 response with `success: false` and a
 * `reason_code`. A request that threw is different: either the OpenTranscribe server never
 * answered (`network`), or it refused the request itself (400 for an endpoint the SSRF guard
 * blocks, 429 when the outbound-request limit is reached, anything else is not a provider fact).
 */
import type { ConnectionTestResponse } from '$lib/api/llmSettings';
import { getErrorMessage, getErrorStatus } from '$lib/utils/apiError';

export type TestFailure = { network: true } | { network: false; result: ConnectionTestResponse };

export function testFailureFromError(err: unknown): TestFailure {
  const status = getErrorStatus(err);
  if (status === undefined) return { network: true };
  const reason_code =
    status === 400 ? 'endpoint_blocked' : status === 429 ? 'rate_limited' : 'unknown';
  return {
    network: false,
    result: { success: false, status: 'failed', message: getErrorMessage(err, ''), reason_code },
  };
}
