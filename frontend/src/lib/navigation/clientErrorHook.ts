import type { HandleClientError } from '@sveltejs/kit/hooks';

/**
 * The app's client `handleError` hook (https://svelte.dev/docs/kit/hooks#Shared-hooks-handleError),
 * exported as `handleError` by `src/hooks.client.ts`.
 *
 * Keeps SvelteKit's default behaviour (log an unexpected error, return nothing so the caught
 * error's status and message stand) and adds one thing: a route module that failed to
 * download while the page was booting reloads the page once instead of leaving the app on
 * its error page (`$lib/navigation/moduleLoadRecovery`, D-068).
 *
 * The recovery is imported on demand: this hook is bundled into the entry chunk, whose size is
 * gated (`scripts/check-bundle-budget.mjs`). The failure it reacts to is a request the browser
 * cancelled or could not find, and the import is a new request made after it.
 * @returns Nothing for an app or framework error; for an unknown one, the recovery attempt,
 *   which SvelteKit awaits and which resolves to nothing, so the defaults stand either way.
 */
export const handleClientError = (({ kind, error, event }) => {
  if (kind !== 'unknown') return;
  console.error(error);
  return import('$lib/navigation/moduleLoadRecovery')
    .then(({ recoverFromModuleLoadFailure }) => {
      recoverFromModuleLoadFailure(error, event.url);
    })
    .catch(() => {
      // The recovery could not load either; SvelteKit's error page stays, as without it.
    });
}) satisfies HandleClientError;
