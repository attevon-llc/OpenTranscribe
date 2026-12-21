/**
 * `static/boot-recovery.js`: reload once when the SPA's own start-up code failed to download.
 *
 * DEFECT (D-069 a): Chromium cancelled 15 module requests of the SvelteKit client runtime with
 * `net::ERR_NETWORK_CHANGED` while a page booted. SvelteKit starts the app from an inline
 * `import(...)` with no `catch`, so the failure surfaced only as an unhandled rejection, the
 * page stayed blank, and the `handleError` recovery (`moduleLoadRecovery`) never ran: it lives
 * in the code that failed to load. The boot script is a classic `<script src>` in `app.html`,
 * loaded before that inline import, so it is in place when the import fails.
 *
 * The script is evaluated here with fakes for the four globals it reads.
 */
import { describe, it, expect, vi } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';

import { RELOAD_GUARD_KEY, RELOAD_GUARD_WINDOW_MS } from './moduleLoadRecovery';

const SCRIPT = fs.readFileSync(path.resolve(__dirname, '../../../static/boot-recovery.js'), 'utf8');
const APP_HTML = fs.readFileSync(path.resolve(__dirname, '../../app.html'), 'utf8');
const PAGE = 'http://localhost:5173/files/abc';
const BOOT_FAILURE = new TypeError(
  'Failed to fetch dynamically imported module: http://localhost:5173/node_modules/@sveltejs/kit/src/runtime/client/client-entry.js'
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

/** The page as the boot script sees it; `rendered` is whether the app put anything in #app. */
function bootPage(rendered: boolean, storage: Storage | null = memoryStorage()) {
  const app = document.createElement('div');
  app.id = 'app';
  app.appendChild(document.createElement('script'));
  if (rendered) app.appendChild(document.createElement('main'));
  let handler: ((event: { reason: unknown }) => void) | null = null;
  const reload = vi.fn();
  const win = {
    addEventListener: (type: string, listener: (event: { reason: unknown }) => void) => {
      if (type === 'unhandledrejection') handler = listener;
    },
  };
  const doc = { getElementById: (id: string) => (id === 'app' ? app : null) };
  const loc = { href: PAGE, reload };
  const session = {
    getItem: (key: string) => {
      if (storage === null) throw new DOMException('denied', 'SecurityError');
      return storage.getItem(key);
    },
    setItem: (key: string, value: string) => storage?.setItem(key, value),
  };
  new Function('window', 'document', 'location', 'sessionStorage', SCRIPT)(win, doc, loc, session);
  return {
    reload,
    storage,
    reject: (reason: unknown) => {
      expect(handler, 'the script listens for unhandled rejections').not.toBeNull();
      handler?.({ reason });
    },
  };
}

describe('static/boot-recovery.js', () => {
  it('is loaded by app.html before SvelteKit starts the app, with a cache-busting digest', () => {
    const tag = '<script src="/boot-recovery.js?v=%sveltekit.env.PUBLIC_BOOT_RECOVERY_VERSION%">';
    expect(APP_HTML).toContain(tag);
    expect(APP_HTML.indexOf(tag)).toBeLessThan(APP_HTML.indexOf('%sveltekit.body%'));
  });

  it('reloads once when the start-up import failed and nothing has rendered', () => {
    const page = bootPage(false);

    page.reject(BOOT_FAILURE);

    expect(page.reload).toHaveBeenCalledTimes(1);
    expect(page.storage?.getItem(RELOAD_GUARD_KEY)).toMatch(new RegExp(` ${PAGE}$`));
  });

  it('shares the route-module recovery guard, so the two can never reload in a loop', () => {
    const page = bootPage(false);
    page.storage?.setItem(RELOAD_GUARD_KEY, `${Date.now()} ${PAGE}`);

    page.reject(BOOT_FAILURE);

    expect(page.reload).not.toHaveBeenCalled();
  });

  it('reloads again once the guard window has passed', () => {
    const page = bootPage(false);
    page.storage?.setItem(RELOAD_GUARD_KEY, `${Date.now() - RELOAD_GUARD_WINDOW_MS - 1} ${PAGE}`);

    page.reject(BOOT_FAILURE);

    expect(page.reload).toHaveBeenCalledTimes(1);
  });

  it('leaves a running app alone: a lazy import failing later is not a failed start', () => {
    const page = bootPage(true);

    page.reject(BOOT_FAILURE);

    expect(page.reload).not.toHaveBeenCalled();
  });

  it.each([
    ['an API error', new Error('Request failed with status code 500')],
    ['a string', 'Failed to fetch dynamically imported module'],
    ['nothing', undefined],
  ])('ignores %s', (_label, reason) => {
    const page = bootPage(false);

    page.reject(reason);

    expect(page.reload).not.toHaveBeenCalled();
  });

  it('without storage there is no guard, so there is no reload', () => {
    const page = bootPage(false, null);

    page.reject(BOOT_FAILURE);

    expect(page.reload).not.toHaveBeenCalled();
  });
});
