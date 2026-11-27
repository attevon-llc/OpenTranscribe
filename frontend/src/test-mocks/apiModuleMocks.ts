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
