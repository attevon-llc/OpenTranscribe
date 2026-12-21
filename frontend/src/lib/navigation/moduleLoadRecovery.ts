/**
 * Recover from a route module that failed to download while the page was starting (D-068).
 *
 * The SPA loads each route's code with a dynamic `import()`. When that request fails (a Wi-Fi
 * or VPN switch makes Chromium cancel it with `net::ERR_NETWORK_CHANGED`, or a deploy replaced
 * the hashed chunk), SvelteKit cannot fall back to a server render on the page it is booting,
 * so it shows the root error page and stays there (`server_fallback` in
 * `@sveltejs/kit/src/runtime/client/client.js`). Importing the same URL again does not help:
 * the browser keeps the failed fetch in the document's module map
 * (https://html.spec.whatwg.org/multipage/webappapis.html#fetching-scripts), so only a new
 * document fetches it again. Vite documents the same remedy for its own preload failures
 * (https://vite.dev/guide/build#load-error-handling): reload the page.
 *
 * The reload happens at most once per page within {@link RELOAD_GUARD_WINDOW_MS}, recorded in
 * `sessionStorage`, so a module that is really missing shows the error page instead of
 * reloading forever. Without storage there is no guard, so there is no reload either.
 * A client-side navigation to another URL is left alone: SvelteKit already turns that failure
 * into a full page load of the target.
 */

/**
 * What engines say when a dynamic `import()` cannot be fetched: Chromium "Failed to fetch
 * dynamically imported module", Firefox "error loading dynamically imported module", Safari
 * "Importing a module script failed".
 */
const FAILED_IMPORT = /dynamically imported module|Importing a module script failed/i;

export const RELOAD_GUARD_KEY = 'ot:module-load-reload';
export const RELOAD_GUARD_WINDOW_MS = 30_000;

/** The parts of `window` this module uses, so tests can pass a fake. */
export interface ReloadableWindow {
  location: { href: string; reload: () => void };
  readonly sessionStorage: Storage;
}

/** True only for the error a browser raises when a dynamic `import()` cannot be fetched. */
export function isModuleLoadFailure(error: unknown): boolean {
  return error instanceof Error && FAILED_IMPORT.test(error.message);
}

/**
 * Reload the page once when the module for the page being shown failed to load.
 *
 * The guard is stored as `<epoch ms> <href>`: the page it reloaded and when.
 * @param error The error SvelteKit passed to `handleError`.
 * @param eventUrl The URL SvelteKit was loading (`event.url`).
 * @param win The window to reload; `window` in the app.
 * @param now Milliseconds since the epoch.
 * @returns Whether a reload was started.
 */
export function recoverFromModuleLoadFailure(
  error: unknown,
  eventUrl: URL,
  win: ReloadableWindow = window,
  now: number = Date.now()
): boolean {
  const href = eventUrl.href;
  if (!isModuleLoadFailure(error) || href !== win.location.href) return false;
  try {
    const [at, ...page] = (win.sessionStorage.getItem(RELOAD_GUARD_KEY) ?? '').split(' ');
    if (page.join(' ') === href && now - Number(at) < RELOAD_GUARD_WINDOW_MS) return false;
    win.sessionStorage.setItem(RELOAD_GUARD_KEY, `${now} ${href}`);
  } catch {
    return false;
  }
  win.location.reload();
  return true;
}
