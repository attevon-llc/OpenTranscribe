# frontend/src/routes

## Purpose

SvelteKit pages for the OpenTranscribe SPA. The app ships as a static single-page app
(`@sveltejs/adapter-static`, `fallback: index.html`), so all data loading is **client-only** —
there is no server-side rendering of app data.

## Key files

- `+page.svelte` — `/` home gallery (coordinator for `$components/gallery/*`; server-driven
  filter/sort/pagination via `URLSearchParams`).
- `files/[id]/+page.svelte` (+ `+page.ts` with `export const ssr = false`) — file detail:
  player, transcript, comments, export.
- `speakers/+page.svelte` — speaker clusters/profiles/inbox (coordinator for `$components/speakers/*`).
- `search/+page.svelte` (+ `+page.ts`, `ssr = false`) — hybrid search.
- `file-status/+page.svelte` — processing/task dashboard (`$components/fileStatus/UserFileStatus.svelte`). Reached from
  Settings → System → File status → Open full screen, not from the navbar. When opened that way
  (`?from=settings&section=...`) it shows a "Back to Settings" control that reopens the modal on the same
  section; browser Back does the same via `SettingsModal`'s `afterNavigate` (`$lib/settings/returnToSettings`).
- `login/`, `register/`, `forgot-password/`, `reset-password/`, `accept-invite/`,
  `verify-email/` — auth pages. `login/` also hosts the OIDC callback landing (the IdP's
  registered redirect URI points **here**, never at `/api/auth/oidc/callback`), the login
  banner, the MFA challenge and the forced-MFA-enrolment step.
  `accept-invite/` redeems an admin invitation — for an external `auth_type` it collects no
  password at all and hands the user to the identity provider.
- `trash/+page.svelte` — the trash (#1101): list, restore, delete forever, empty trash. Rows and buttons
  come only from `GET /files/trash` (`can_restore`/`can_purge`); rows are `$components/trash/TrashTable`,
  day counting is `$lib/trash/rowState`. Reloads on the `file-trashed`/`file-restored` window events.
- `+layout.svelte` — app shell (navbar, theme, toasts, websocket wiring).
- `+error.svelte` — error/404 boundary; renders `$page.status`/`$page.error`, friendly i18n copy.

## Conventions / patterns

- Pages are **coordinators**: they own data fetching (via `$lib/api/*` + `$lib/axios`), WebSocket/SSE,
  and source-of-truth state, and delegate rendering to thin children under `$components/*`.
- i18n via `$t` from `$stores/app/locale`; import components via `$components`, libs via `$lib`,
  stores via `$stores`.

## How it connects

- Composes feature components from `src/components/*`; shares state via `src/stores/*`; talks to
  the FastAPI backend through `$lib/api/*`.

## Gotchas

- **Warm route code from the layout, not with `data-sveltekit-preload-code="eager"`.** SvelteKit scans
  for those attributes once per navigation, and the navbar only exists after auth resolves, so the
  scan misses the nav links until the first click, which is the click that needs the chunks.
  `+layout.svelte` calls `preloadCode(route)` (**one call per route**: it takes a single route id such as
  `/files/[id]`, not a pathname, since Kit 3) 600 ms after sign-in for search, speakers, chat (capability-gated),
  a file page and file-status. A short timer, not `whenIdle`: a live page rarely reports idle before
  its 4 s timeout. Measured on a prod build, Search/Chat click-to-content 160 -> 125 / 164 -> 115 ms.
- **The file page's first `GET /files/{id}` joins the gallery's hover prefetch** (`apiCache`,
  `cacheKey.fileDetail`) and consumes the entry; the prefetch used to write a cache nothing read, so
  hover + click fetched the file twice. Only the first load does this (`getFileDetail(id, { fromPrefetch: true, ... })` in `$lib/fileDetail/fileDetailData`);
  reprocess/retry always hit the server. Likewise `mediaStream.open(id, keepCached)` (`$lib/fileDetail/mediaStream`) keeps the prefetched
  stream URL on first load instead of clearing it and re-requesting.

- **Don't paint a page against placeholder config and then correct it — gate the render on the
  fetch.** `login/+page.svelte` initialises `authMethods` to a local-only deployment
  (`oidc_enabled: false`, `ldap_enabled: false`, `allow_registration: false`) and then replaces
  it with `getAuthMethods()`. On any deployment that actually enables SSO the answer _differs_
  from those defaults, so the SSO buttons, the PKI button and the register link were inserted
  into an already-painted card — moving the submit button under the user's cursor. It is a real
  CLS defect for anyone on a slow connection, and it made the whole auth E2E suite
  non-deterministic: `wait_for_selector('#email')` returned on the pre-fetch paint, the fills
  succeeded, and the click then raced the reflow. **58 auth tests failed this way on
  2026-09-06** while the same files passed 29/29 against an idle stack — the fetch is only slow
  enough to lose when the machine is busy, which is exactly when the gate runs. It stayed hidden
  for months because the local-only defaults _matched_ reality whenever OIDC was off; enabling
  Keycloak is what exposed it. The card now renders a spinner until `authMethodsLoaded`.
  ⚠️ That flag must be set in a **`finally`** — this `onMount` body has no try/catch of its own,
  so gating the UI on a request that can reject would strand the page on its placeholder and
  turn a transient backend blip into "nobody can sign in". Fail **open** to the local form.
  ⚠️ **The `finally` is necessary but NOT sufficient: NOTHING in `onMount` may throw before it
  is reached.** Gating the render made every earlier statement in that function load-bearing —
  a throw above the `try` skips the fetch, skips the `finally`, leaves `authMethodsLoaded`
  false **forever**, and pins the user to the spinner with no way to sign in _at all_, not even
  with local credentials. Before the gate the identical throw was survivable, because the form
  was already painted; the gate is what converts it into a lockout. This was real, not
  theoretical: the OIDC-callback preamble ran ahead of the `try` and calls
  `sessionStorage.getItem()` unconditionally, and merely _touching_ `sessionStorage` throws
  `SecurityError` in a browser configured to block site storage (`setItem` also throws on
  quota) — neither is under our control, and the affected user is one returning from their
  IdP. That preamble now has its own `try/catch` that logs, clears `oidcLoading`, toasts
  `auth.loginFailed` and falls through to the credential form. **If you add anything to this
  `onMount` above the fetch, it needs the same treatment.** `page.test.ts`'s
  `login/+page — the auth-methods gate` describe pins all four paths (gate opens, fetch
  rejects, OIDC preamble throws, `sessionStorage` blocked); each has a demonstrated failing
  control, so none can pass vacuously.
- This is a static SPA — `+page.ts` load runs in the browser; data-loading routes set `ssr = false`.
  Don't add server `load` functions expecting a Node server; there is none in production.
- `+error.svelte` is the catch-all for unmatched routes (no real 404 from a server).
