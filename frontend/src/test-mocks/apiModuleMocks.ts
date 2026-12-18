/**
 * Typed handle on an auto-mocked API module (`vi.mock('$lib/api/tags')`). Tests feed the
 * component partial wire rows, so every function resolves to `unknown` here instead of the
 * strict response type that `vi.mocked(module)` would demand.
 */
import { vi, type Mock } from 'vitest';

export type LooseApiMock<M> = {
  [K in keyof M]: M[K] extends (...args: infer A) => unknown
    ? Mock<(...args: A) => Promise<unknown>>
    : M[K];
};

export const looseApiMock = <M extends object>(apiModule: M): LooseApiMock<M> =>
  vi.mocked(apiModule) as unknown as LooseApiMock<M>;

/**
 * `vi.mock('$lib/axios', ...)` body: the real module, so `isRequestCancelled` classifies a
 * cancelled request the way the app does, with the default client replaced by `client`.
 */
export async function axiosModuleWith(
  importOriginal: () => Promise<unknown>,
  client: unknown
): Promise<Record<string, unknown>> {
  return { ...((await importOriginal()) as Record<string, unknown>), default: client };
}

/**
 * `vi.mock('$lib/api/apiCache', ...)` body: no cache. The real one is a module-level singleton
 * that would leak between tests, so every read calls straight through to its fetcher.
 */
export function passThroughApiCache(keys: string[], ttls: string[]) {
  return {
    apiCache: { getOrFetch: (_key: string, fetchFn: () => unknown) => fetchFn() },
    cacheKey: Object.fromEntries(keys.map((key) => [key, () => key])),
    CacheTTL: Object.fromEntries(ttls.map((ttl) => [ttl, 0])),
  };
}
