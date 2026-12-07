/**
 * A boolean preference remembered per device in `localStorage` as a store. Storage can be missing
 * or throw (private modes, sandboxed frames), so every access is guarded: the flag then holds its
 * default and the choice lasts for the page view only.
 */
import { writable, type Readable } from 'svelte/store';

export interface StoredFlag extends Readable<boolean> {
  set(value: boolean): void;
}

export function createStoredFlag(key: string, defaultValue: boolean): StoredFlag {
  let initial = defaultValue;
  try {
    const stored = globalThis.localStorage?.getItem(key);
    if (stored === 'on') initial = true;
    else if (stored === 'off') initial = false;
  } catch {
    // keep the default
  }
  const store = writable(initial);
  return {
    subscribe: store.subscribe,
    set(value) {
      store.set(value);
      try {
        globalThis.localStorage?.setItem(key, value ? 'on' : 'off');
      } catch {
        // Storage full or blocked: the choice holds for this page view only.
      }
    },
  };
}
