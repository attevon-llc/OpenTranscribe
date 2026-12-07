/**
 * One of a fixed set of values remembered per device in `localStorage` as a store: the enum
 * sibling of `createStoredFlag`. A stored value outside `values` is ignored (an old build's
 * choice must not leak in), and storage that is missing or throws leaves the choice for the
 * page view only.
 */
import { writable, type Readable } from 'svelte/store';

export interface StoredChoice<T extends string> extends Readable<T> {
  set(value: T): void;
}

export function createStoredChoice<T extends string>(
  key: string,
  values: readonly T[],
  defaultValue: T
): StoredChoice<T> {
  let initial = defaultValue;
  try {
    const stored = globalThis.localStorage?.getItem(key);
    const known = values.find((value) => value === stored);
    if (known !== undefined) initial = known;
  } catch {
    // keep the default
  }
  const store = writable<T>(initial);
  return {
    subscribe: store.subscribe,
    set(value) {
      if (!values.includes(value)) return;
      store.set(value);
      try {
        globalThis.localStorage?.setItem(key, value);
      } catch {
        // Storage full or blocked: the choice holds for this page view only.
      }
    },
  };
}
