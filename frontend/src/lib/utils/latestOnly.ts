/**
 * Latest-wins async loading, shared by every surface whose requests overlap (filter facets, the
 * tag library, impact previews, a dialog's selection lookup).
 *
 * Two calls of the same loader can settle in either order. `latestOnly` wraps a loader so that
 * only the NEWEST call reports a value or an error; an older call that settles later gets
 * `superseded` and must leave the state alone. A request cancelled at sign-out is reported as
 * `cancelled` instead of a failure, because nothing new is worth showing.
 */
import { isRequestCancelled } from '$lib/axios';

/** What one call means for the caller that started it. */
export type LatestOutcome<T> =
  | { kind: 'ok'; value: T }
  | { kind: 'error'; message: string; cause: unknown }
  | { kind: 'cancelled' }
  | { kind: 'superseded' };

/** Turn a caught value into something renderable, without swallowing it. */
export function describeError(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** The wrapped loader. `invalidate()` supersedes every call still in flight. */
export type LatestLoader<A extends unknown[], T> = ((...args: A) => Promise<LatestOutcome<T>>) & {
  invalidate: () => void;
};

export function latestOnly<A extends unknown[], T>(
  load: (...args: A) => Promise<T>
): LatestLoader<A, T> {
  let newest = 0;
  const run = async (...args: A): Promise<LatestOutcome<T>> => {
    const ticket = ++newest;
    const isStale = () => ticket !== newest;
    try {
      const value = await load(...args);
      return isStale() ? { kind: 'superseded' } : { kind: 'ok', value };
    } catch (cause) {
      if (isStale()) return { kind: 'superseded' };
      if (isRequestCancelled(cause)) return { kind: 'cancelled' };
      return { kind: 'error', message: describeError(cause), cause };
    }
  };
  return Object.assign(run, {
    // For state that moves on without starting another load (a selection cleared mid-request).
    invalidate: () => {
      newest += 1;
    },
  });
}
