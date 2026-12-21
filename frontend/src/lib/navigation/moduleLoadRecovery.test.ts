import { describe, it, expect, vi } from 'vitest';

import {
  RELOAD_GUARD_KEY,
  RELOAD_GUARD_WINDOW_MS,
  isModuleLoadFailure,
  recoverFromModuleLoadFailure,
} from './moduleLoadRecovery';

const PAGE = 'http://localhost:5173/';
const CHROMIUM = new TypeError(
  'Failed to fetch dynamically imported module: http://localhost:5173/_app/immutable/nodes/2.js'
);

function memoryStorage(): Storage {
  const data = new Map<string, string>();
  return {
    get length() {
      return data.size;
    },
    clear: () => data.clear(),
    getItem: (key: string) => data.get(key) ?? null,
    key: (index: number) => [...data.keys()][index] ?? null,
    removeItem: (key: string) => void data.delete(key),
    setItem: (key: string, value: string) => void data.set(key, value),
  };
}

function fakeWindow(href = PAGE, storage: Storage | null = memoryStorage()) {
  const reload = vi.fn();
  return {
    win: {
      location: { href, reload },
      get sessionStorage(): Storage {
        if (storage === null) throw new DOMException('denied', 'SecurityError');
        return storage;
      },
    },
    reload,
    storage,
  };
}

describe('isModuleLoadFailure', () => {
  it.each([
    ['Chromium', CHROMIUM],
    ['Firefox', new TypeError('error loading dynamically imported module: http://x/nodes/2.js')],
    ['Safari', new TypeError('Importing a module script failed.')],
  ])('recognises the %s message', (_engine, error) => {
    expect(isModuleLoadFailure(error)).toBe(true);
  });

  it.each([
    ['an app error', new Error('Request failed with status code 500')],
    ['a plain object', { message: 'Failed to fetch dynamically imported module' }],
    ['a string', 'Failed to fetch dynamically imported module'],
    ['nothing', undefined],
  ])('ignores %s', (_label, error) => {
    expect(isModuleLoadFailure(error)).toBe(false);
  });
});

describe('recoverFromModuleLoadFailure', () => {
  it('reloads the page once when its own route module failed to load', () => {
    const { win, reload } = fakeWindow();

    expect(recoverFromModuleLoadFailure(CHROMIUM, new URL(PAGE), win, 1_000)).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('does not reload a second time inside the guard window, so a missing module cannot loop', () => {
    const { win, reload } = fakeWindow();

    recoverFromModuleLoadFailure(CHROMIUM, new URL(PAGE), win, 1_000);
    const again = recoverFromModuleLoadFailure(
      CHROMIUM,
      new URL(PAGE),
      win,
      1_000 + RELOAD_GUARD_WINDOW_MS - 1
    );

    expect(again).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('reloads again once the guard window has passed', () => {
    const { win, reload } = fakeWindow();

    recoverFromModuleLoadFailure(CHROMIUM, new URL(PAGE), win, 1_000);
    recoverFromModuleLoadFailure(CHROMIUM, new URL(PAGE), win, 1_000 + RELOAD_GUARD_WINDOW_MS);

    expect(reload).toHaveBeenCalledTimes(2);
  });

  it('records the guard against the page it reloads', () => {
    const { win, storage } = fakeWindow();

    recoverFromModuleLoadFailure(CHROMIUM, new URL(PAGE), win, 1_000);

    expect(storage?.getItem(RELOAD_GUARD_KEY)).toBe(`1000 ${PAGE}`);
  });

  it('a guard for another page does not stop this one', () => {
    const { win, reload, storage } = fakeWindow();
    storage?.setItem(RELOAD_GUARD_KEY, `1000 ${PAGE}search`);

    expect(recoverFromModuleLoadFailure(CHROMIUM, new URL(PAGE), win, 1_001)).toBe(true);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it('leaves a client-side navigation to SvelteKit, which already falls back to a full load', () => {
    const { win, reload } = fakeWindow();

    expect(recoverFromModuleLoadFailure(CHROMIUM, new URL(`${PAGE}search`), win, 1_000)).toBe(
      false
    );
    expect(reload).not.toHaveBeenCalled();
  });

  it('never reloads for an error that is not a failed module load', () => {
    const { win, reload } = fakeWindow();

    expect(recoverFromModuleLoadFailure(new Error('boom'), new URL(PAGE), win, 1_000)).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });

  it('does not reload when the guard cannot be stored, since nothing would stop a loop', () => {
    const { win, reload } = fakeWindow(PAGE, null);

    expect(recoverFromModuleLoadFailure(CHROMIUM, new URL(PAGE), win, 1_000)).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });
});
